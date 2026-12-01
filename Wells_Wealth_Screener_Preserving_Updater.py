"""
Wells Wealth — Safe Stock Screener Price & Market Cap Updater
============================================================

Purpose
-------
Refresh ONLY these two fields in the existing GitHub screener CSV:
    - lastPrice
    - marketCap

Everything else in Stock_Screener_PRO.csv is preserved:
    - all existing columns
    - all existing screener calculations and scores
    - all existing ticker rows
    - existing column order

The script reads the canonical screener CSV from GitHub first, then
falls back to a local Stock_Screener_PRO.csv if GitHub is unavailable.

It reads the ticker universe from GitHub Tickers.csv. Tickers missing
from the screener are appended as new rows; existing rows are never
deleted. If Yahoo Finance fails for a ticker, its previous lastPrice
and marketCap values are retained.

Requirements:
    py -m pip install yfinance pandas

Run this script from the same folder where you keep Tickers.csv and,
optionally, a local Stock_Screener_PRO.csv.

IMPORTANT:
This script creates/updates a LOCAL Stock_Screener_PRO.csv.
It does not push commits to GitHub automatically. Review the output,
then commit and push the CSV to your WWR repository.
"""

from pathlib import Path
from datetime import datetime, timezone
import time

import pandas as pd
import yfinance as yf


# ============================================================
# CONFIGURATION
# ============================================================

BASE_DIR = Path(__file__).resolve().parent

GITHUB_RAW_BASE = (
    "https://raw.githubusercontent.com/"
    "WellsWealth/WWR/main/"
)

TICKERS_URL = GITHUB_RAW_BASE + "Tickers.csv"
SCREENER_URL = GITHUB_RAW_BASE + "Stock_Screener_PRO.csv"

TICKERS_FILE = BASE_DIR / "Tickers.csv"
OUTPUT_FILE = BASE_DIR / "Stock_Screener_PRO.csv"
STATUS_FILE = BASE_DIR / "Ticker_Status.csv"

MAX_RETRIES = 3
RETRY_DELAY_SECONDS = 2
PRICE_HISTORY_PERIOD = "5d"


# ============================================================
# GENERAL HELPERS
# ============================================================

def read_csv_source(url, local_path, description):
    """Try GitHub first; fall back to the local CSV if available."""
    try:
        df = pd.read_csv(url)
        print(f"{description} loaded from GitHub.")
        return df
    except Exception as github_error:
        print(f"Could not load {description} from GitHub: {github_error}")

    if local_path.exists():
        try:
            df = pd.read_csv(local_path)
            print(f"Using local {local_path.name}.")
            return df
        except Exception as local_error:
            raise RuntimeError(
                f"Could not read local {description}: {local_error}"
            ) from local_error

    raise FileNotFoundError(
        f"{description} was unavailable from GitHub and "
        f"{local_path.name} was not found locally."
    )


def clean_ticker_list(tickers_df):
    if "ticker" not in tickers_df.columns:
        raise ValueError("Tickers.csv must contain a 'ticker' column.")

    tickers = (
        tickers_df["ticker"]
        .dropna()
        .astype(str)
        .str.strip()
    )
    tickers = tickers[tickers.ne("")].drop_duplicates().tolist()

    if not tickers:
        raise ValueError("No valid tickers were found in Tickers.csv.")

    return tickers


def valid_number(value):
    """Return a positive finite numeric value, otherwise None."""
    try:
        number = float(value)
        if pd.notna(number) and number > 0 and number != float("inf"):
            return number
    except (TypeError, ValueError, OverflowError):
        pass
    return None


def get_previous_value(row, column):
    if column not in row.index:
        return None
    return valid_number(row[column])


# ============================================================
# YAHOO FINANCE REFRESH
# ============================================================

def fetch_ticker_update(ticker, previous_row):
    """
    Refresh one ticker's price and market cap.

    Price and market cap are handled independently. A failure to fetch
    one field does not prevent the other field from being refreshed.
    Existing values are retained whenever a fresh value is unavailable.
    """
    previous_price = get_previous_value(previous_row, "lastPrice")
    previous_market_cap = get_previous_value(previous_row, "marketCap")

    result = {
        "ticker": ticker,
        "lastPrice": previous_price,
        "marketCap": previous_market_cap,
    }

    price_refreshed = False
    market_cap_refreshed = False
    errors = []

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            stock = yf.Ticker(ticker)

            # Fetch the latest non-null close for THIS ticker.
            # This avoids blank prices caused by using the last row
            # of a multi-ticker download where trading dates differ.
            try:
                history = stock.history(
                    period=PRICE_HISTORY_PERIOD,
                    auto_adjust=False
                )
                if (
                    history is not None
                    and not history.empty
                    and "Close" in history.columns
                ):
                    closes = pd.to_numeric(
                        history["Close"], errors="coerce"
                    ).dropna()

                    if not closes.empty:
                        fresh_price = valid_number(closes.iloc[-1])
                        if fresh_price is not None:
                            result["lastPrice"] = fresh_price
                            price_refreshed = True
            except Exception as exc:
                errors.append(f"price: {exc}")

            # Try fast_info first for market cap.
            try:
                fast_info = stock.fast_info
                fresh_market_cap = valid_number(
                    fast_info.get("market_cap")
                )
                if fresh_market_cap is not None:
                    result["marketCap"] = fresh_market_cap
                    market_cap_refreshed = True
            except Exception as exc:
                errors.append(f"fast_info: {exc}")

            # Fall back to get_info only when market cap is still missing.
            if not market_cap_refreshed:
                try:
                    info = stock.get_info()
                    fresh_market_cap = valid_number(
                        info.get("marketCap")
                    )
                    if fresh_market_cap is not None:
                        result["marketCap"] = fresh_market_cap
                        market_cap_refreshed = True
                except Exception as exc:
                    errors.append(f"get_info: {exc}")

            # If both fields were refreshed, no retry is needed.
            if price_refreshed and market_cap_refreshed:
                break

            # If either field is missing, retry the ticker.
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY_SECONDS * attempt)

        except Exception as exc:
            errors.append(str(exc))
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_DELAY_SECONDS * attempt)

    status_parts = []

    if not price_refreshed:
        status_parts.append(
            "Price retained from prior CSV"
            if previous_price is not None
            else "Price unavailable"
        )

    if not market_cap_refreshed:
        status_parts.append(
            "Market cap retained from prior CSV"
            if previous_market_cap is not None
            else "Market cap unavailable"
        )

    if errors:
        # Keep the status report useful without making it excessively long.
        status_parts.append("Yahoo detail: " + " ; ".join(errors[-2:]))

    status = "OK" if not status_parts else " | ".join(status_parts)

    return result, {
        "ticker": ticker,
        "status": status,
        "price_refreshed": price_refreshed,
        "market_cap_refreshed": market_cap_refreshed,
        "lastPrice": result["lastPrice"],
        "marketCap": result["marketCap"],
    }


# ============================================================
# MAIN UPDATE
# ============================================================

def main():
    run_started = datetime.now(timezone.utc)

    # Load the existing full screener first. GitHub is the canonical
    # source, so a previous local test file cannot accidentally replace
    # the 51-column GitHub dataset.
    screener_df = read_csv_source(
        SCREENER_URL,
        OUTPUT_FILE,
        "Existing Stock_Screener_PRO.csv"
    )

    if "ticker" not in screener_df.columns:
        raise ValueError(
            "The existing Stock_Screener_PRO.csv has no 'ticker' column. "
            "No output was written."
        )

    # Require the target columns to exist. Do not silently create a
    # different schema if the GitHub source is not the expected screener.
    required_columns = ["lastPrice", "marketCap"]
    missing_columns = [
        column for column in required_columns
        if column not in screener_df.columns
    ]
    if missing_columns:
        raise ValueError(
            "The GitHub screener is missing expected columns: "
            + ", ".join(missing_columns)
            + ". No output was written."
        )

    tickers_df = read_csv_source(
        TICKERS_URL,
        TICKERS_FILE,
        "Tickers.csv"
    )
    tickers = clean_ticker_list(tickers_df)

    # Normalize ticker values for matching while preserving original
    # display values and every other column.
    screener_df["ticker"] = (
        screener_df["ticker"].astype(str).str.strip()
    )

    # Ensure the target numeric columns can hold refreshed numeric values.
    # Other columns are not modified.
    for column in required_columns:
        screener_df[column] = pd.to_numeric(
            screener_df[column], errors="coerce"
        )

    existing_tickers = set(screener_df["ticker"].dropna().tolist())

    # Append any ticker present in Tickers.csv but missing from the
    # existing screener. All existing columns remain in the same order.
    missing_tickers = [
        ticker for ticker in tickers
        if ticker not in existing_tickers
    ]

    if missing_tickers:
        print(
            "\nAppending tickers missing from the existing screener: "
            + ", ".join(missing_tickers)
        )
        new_rows = pd.DataFrame(
            [{column: pd.NA for column in screener_df.columns}
             for _ in missing_tickers],
            columns=screener_df.columns
        )
        new_rows["ticker"] = missing_tickers
        screener_df = pd.concat(
            [screener_df, new_rows],
            ignore_index=True
        )

    # Preserve the screener's current row order. Only refresh rows in
    # the ticker universe; other rows and columns remain untouched.
    ticker_to_index = {
        ticker: index
        for index, ticker in screener_df["ticker"].items()
    }

    print("\n" + "=" * 65)
    print("WELLS WEALTH — SAFE PRICE & MARKET CAP REFRESH")
    print("=" * 65)
    print(f"Tickers in Tickers.csv: {len(tickers)}")
    print(f"Rows in existing screener: {len(screener_df)}")
    print(f"Columns preserved: {len(screener_df.columns)}")
    print("Refreshing ONLY: lastPrice, marketCap\n")

    status_rows = []

    for count, ticker in enumerate(tickers, start=1):
        row_index = ticker_to_index[ticker]
        previous_row = screener_df.loc[row_index].copy()

        updated, status_row = fetch_ticker_update(
            ticker,
            previous_row
        )

        screener_df.at[row_index, "lastPrice"] = updated["lastPrice"]
        screener_df.at[row_index, "marketCap"] = updated["marketCap"]

        status_rows.append(status_row)

        print(
            f"[{count:>2}/{len(tickers)}] {ticker:<12} "
            f"Price: {updated['lastPrice']} | "
            f"Market cap: {updated['marketCap']} | "
            f"{status_row['status']}"
        )

    # Save to a temporary file first, then replace the destination.
    # This reduces the chance of leaving a partially written CSV.
    temp_output = OUTPUT_FILE.with_name(
        OUTPUT_FILE.stem + ".tmp" + OUTPUT_FILE.suffix
    )
    screener_df.to_csv(temp_output, index=False)
    temp_output.replace(OUTPUT_FILE)

    status_df = pd.DataFrame(status_rows)
    status_df.insert(
        1,
        "run_utc",
        run_started.strftime("%Y-%m-%d %H:%M:%S")
    )
    status_df.to_csv(STATUS_FILE, index=False)

    prices_refreshed = sum(
        row["price_refreshed"] for row in status_rows
    )
    caps_refreshed = sum(
        row["market_cap_refreshed"] for row in status_rows
    )
    both_refreshed = sum(
        row["price_refreshed"] and row["market_cap_refreshed"]
        for row in status_rows
    )

    print("\n" + "=" * 65)
    print("UPDATE COMPLETE")
    print("=" * 65)
    print(f"Ticker universe:             {len(tickers)}")
    print(f"Rows in output:              {len(screener_df)}")
    print(f"Columns in output:           {len(screener_df.columns)}")
    print(f"Prices refreshed:            {prices_refreshed}/{len(tickers)}")
    print(f"Market caps refreshed:       {caps_refreshed}/{len(tickers)}")
    print(f"Both fields refreshed:       {both_refreshed}/{len(tickers)}")
    print(f"\nUpdated full screener: {OUTPUT_FILE}")
    print(f"Refresh report:       {STATUS_FILE}")
    print("\nIMPORTANT:")
    print("- All original screener columns were preserved.")
    print("- Only lastPrice and marketCap were changed.")
    print("- Failed Yahoo lookups retain their previous values.")
    print("- No tickers were removed.")
    print("- Review the CSV, then commit and push it to GitHub.")
    print("- Refresh Power BI after the GitHub CSV is updated.")


if __name__ == "__main__":
    main()
