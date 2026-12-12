"""Collect a reproducible Nobitex-only research sample (public API, read-only)."""
from __future__ import annotations

import argparse
import json
import time
import os
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from datetime import datetime, timezone
from pathlib import Path

from market_data.nobitex_public import NobitexPublicMarketData
from research.multimarket_history import download_market_bundle
from research.sample_selection import select_behavioral_sample


def _candle_dict(candle):
    return {
        "time": int(candle.timestamp),
        "open": float(candle.open_toman),
        "high": float(candle.high_toman),
        "low": float(candle.low_toman),
        "close": float(candle.close_toman),
        "volume": float(candle.volume),
        "is_closed": bool(candle.is_closed),
    }



class HistoricalArchiveWriteError(RuntimeError):
    """Raised when a durable D1 archive write is not confirmed."""


def _archive_candles(base_url, token, symbol, resolution, candles, inserted_at):
    """Send closed candles to the authenticated append-only D1 archive."""
    url = base_url.rstrip("/") + "/internal/history"
    totals = {"received": len(candles), "batches": 0}
    for offset in range(0, len(candles), 10):
        payload = {
            "symbol": symbol,
            "resolution": resolution,
            "inserted_at": int(inserted_at),
            "candles": candles[offset:offset + 10],
        }
        request = Request(
            url,
            data=json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": "NobitexVirtualTrader-HistoricalArchive/1.0 (GitHub Actions; read-only)",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=30) as response:
                result = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            # Include the HTTP status and a short response excerpt for diagnosis.
            # Never include request headers or the bearer token in the error.
            try:
                response_body = exc.read(1000).decode("utf-8", errors="replace")
            except Exception:
                response_body = ""
            response_body = " ".join(response_body.split())[:400]
            if token:
                response_body = response_body.replace(token, "[REDACTED]")
            detail = f"HTTP {exc.code}"
            if response_body:
                detail += f": {response_body}"
            raise HistoricalArchiveWriteError(
                f"Historical archive write failed for {symbol}/{resolution} ({detail})"
            ) from None
        except Exception as exc:
            raise HistoricalArchiveWriteError(
                f"Historical archive write failed for {symbol}/{resolution} "
                f"({type(exc).__name__})"
            ) from None
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise HistoricalArchiveWriteError(f"Historical archive rejected {symbol}/{resolution}")
        totals["batches"] += 1
    return totals


def collect_sample(
    *,
    candidate_limit=15,
    count_per_group=3,
    all_markets=False,
    request_delay=1.0,
    candles_5m=3000,
    candles_1h=500,
    candles_4h=500,
    client=None,
    clock=time.time,
    sleep=time.sleep,
):
    if not all_markets and (candidate_limit < count_per_group * 3 or candidate_limit > 50):
        raise ValueError("candidate_limit must be >= 3 * count_per_group and <= 50")
    if request_delay < 0:
        raise ValueError("request_delay cannot be negative")
    if min(candles_5m, candles_1h, candles_4h) < 30:
        raise ValueError("Each timeframe target must be at least 30 candles")
    client = client or NobitexPublicMarketData()
    markets = [m for m in client.get_toman_markets() if not m.is_closed]
    markets.sort(key=lambda m: m.volume_quote_toman, reverse=True)
    candidates = markets if all_markets else markets[:candidate_limit]

    candidate_candles = {}
    candidate_errors = {}
    for market in (() if all_markets else candidates):
        try:
            rows = client.get_candles(market.symbol, "5", 500)
            candidate_candles[market.symbol] = [
                _candle_dict(row) for row in rows if row.is_closed
            ]
        except Exception as exc:
            candidate_errors[market.symbol] = f"{type(exc).__name__}: {exc}"
        sleep(request_delay)

    selected = {} if all_markets else select_behavioral_sample(
        candidate_candles, count_per_group=count_per_group,
    )
    end_timestamp = int(clock())
    selected_symbols = (
        [market.symbol for market in candidates]
        if all_markets else
        [item["symbol"] for group in selected.values() for item in group]
    )
    target_counts = {
        "5": candles_5m, "60": candles_1h, "240": candles_4h,
    }
    bundles = {}
    history_errors = {}
    # Keep the research artifact self-contained by default. D1 archival is
    # deliberately opt-in: one HTTP request per small candle batch can exceed
    # Worker CPU limits when thousands of historical candles are collected.
    archive_enabled = os.environ.get("ENABLE_CLOUDFLARE_HISTORY_ARCHIVE", "").strip().lower() == "true"
    archive_base = os.environ.get("CLOUDFLARE_HISTORY_URL", "").strip() if archive_enabled else ""
    archive_token = os.environ.get("CLOUDFLARE_HISTORY_TOKEN", "").strip() if archive_enabled else ""
    if archive_enabled and (not archive_base or not archive_token):
        raise RuntimeError("Cloudflare history archive opt-in requires both archive secrets")
    archive_summary = {}

    def fetch_page(symbol, resolution, count, to_timestamp, page):
        result = client.get_candles(
            symbol, resolution, count,
            to_timestamp=to_timestamp, page=page,
        )
        sleep(request_delay)
        return result

    for symbol in selected_symbols:
        try:
            bundle = download_market_bundle(
                symbol,
                fetch_page=fetch_page,
                end_timestamp=end_timestamp,
                target_counts=target_counts,
                page_size=500,
            )
            if archive_base and archive_token:
                archive_summary[symbol] = {}
                for timeframe, dataset in bundle.timeframes.items():
                    archive_summary[symbol][timeframe] = _archive_candles(
                        archive_base, archive_token, symbol,
                        dataset.resolution, list(dataset.candles), end_timestamp,
                    )
            bundles[symbol] = {
                "complete": bundle.complete,
                "common_start": bundle.common_start,
                "common_end": bundle.common_end,
                "timeframes": {
                    timeframe: {
                        "resolution": data.resolution,
                        "requested_count": data.requested_count,
                        "received_count": len(data.candles),
                        "pages_fetched": data.pages_fetched,
                        "complete": data.complete,
                        "termination_reason": data.termination_reason,
                        "page_diagnostics": list(data.page_diagnostics),
                        "missing_intervals": data.missing_intervals,
                        "candles": list(data.candles),
                    }
                    for timeframe, data in bundle.timeframes.items()
                },
            }
        except HistoricalArchiveWriteError:
            raise
        except Exception as exc:
            history_errors[symbol] = f"{type(exc).__name__}: {exc}"

    return {
        "metadata": {
            "source": "Nobitex public market API",
            "retrieved_at_utc": datetime.fromtimestamp(
                end_timestamp, timezone.utc
            ).isoformat(),
            "end_timestamp": end_timestamp,
            "quote_currency": "IRT",
            "price_filter_toman_exclusive": [1000, 500000],
            "market_selection_mode": "all_eligible_markets" if all_markets else "top_quote_volume_behavior_sample",
            "candidate_limit_by_quote_volume": None if all_markets else candidate_limit,
            "count_per_behavior_group": count_per_group,
            "target_counts": target_counts,
            "request_delay_seconds": request_delay,
            "selection_interpretation": (
                "Behavior groups are relative rankings within the measured "
                "candidate pool, not proof that each selected market meets an "
                "absolute trend or volatility threshold."
            ),
            "real_orders_submitted": 0,
        },
        "selection": selected,
        "candidate_errors": candidate_errors,
        "history_errors": history_errors,
        "archive": {
            "enabled": bool(archive_base and archive_token),
            "writes": archive_summary,
        },
        "markets": bundles,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate-limit", type=int, default=15)
    parser.add_argument("--all-markets", action="store_true", help="Collect every currently eligible open IRT market; bypass behavioral sampling")
    parser.add_argument("--count-per-group", type=int, default=3)
    parser.add_argument("--request-delay", type=float, default=1.0)
    parser.add_argument("--candles-5m", type=int, default=3000)
    parser.add_argument("--candles-1h", type=int, default=500)
    parser.add_argument("--candles-4h", type=int, default=500)
    parser.add_argument("--output", type=Path, default=Path("research-sample.json"))
    args = parser.parse_args()

    result = collect_sample(
        candidate_limit=args.candidate_limit,
        count_per_group=args.count_per_group,
        all_markets=args.all_markets,
        request_delay=args.request_delay,
        candles_5m=args.candles_5m,
        candles_1h=args.candles_1h,
        candles_4h=args.candles_4h,
    )
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    complete = sum(1 for item in result["markets"].values() if item["complete"])
    coverage = {
        symbol: {
            timeframe: {
                "received": len(dataset["candles"]),
                "requested": dataset["requested_count"],
                "complete": dataset["complete"],
                "stop_reason": dataset["termination_reason"],
            }
            for timeframe, dataset in market["timeframes"].items()
        }
        for symbol, market in result["markets"].items()
    }
    print(json.dumps({
        "output": str(args.output),
        "selected_markets": len(result["markets"]) if result["metadata"].get("market_selection_mode") == "all_eligible_markets" else sum(len(group) for group in result["selection"].values()),
        "downloaded_markets": len(result["markets"]),
        "complete_markets": complete,
        "coverage": coverage,
        "candidate_errors": result["candidate_errors"],
        "history_errors": result["history_errors"],
        "archive": result["archive"],
        "real_orders_submitted": 0,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
