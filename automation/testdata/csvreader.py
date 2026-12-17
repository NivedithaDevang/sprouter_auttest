
import os
import io
import ssl
import urllib.request
from pathlib import Path

import pandas as pd
import certifi
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")


def read_csv_from_google_sheets(csv_url):
    context = ssl.create_default_context(cafile=certifi.where())

    request = urllib.request.Request(
        csv_url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(
        request, context=context, timeout=30
    ) as response:
        csv_content = response.read()

    df = pd.read_csv(io.BytesIO(csv_content), header=2)
    df.columns = df.columns.str.strip().str.upper()
    return df.fillna("").to_dict(orient="records")


def get_login_test_data():
    csv_url = os.getenv("LOGIN_CSV_URL")
    if not csv_url:
        raise ValueError("LOGIN_CSV_URL is missing in .env")
    return read_csv_from_google_sheets(csv_url)


def get_individual_test_data():
    csv_url = os.getenv("INDIVIDUAL_CSV_URL")
    if not csv_url:
        raise ValueError("INDIVIDUAL_CSV_URL is missing in .env")
    return read_csv_from_google_sheets(csv_url)


def get_business_test_data():
    csv_url = os.getenv("BUSINESS_CSV_URL")
    if not csv_url:
        raise ValueError("BUSINESS_CSV_URL is missing in .env")
    return read_csv_from_google_sheets(csv_url)


def get_reset_password_test_data():
    csv_url = os.getenv("RESET_PASSWORD_URL")
    if not csv_url:
        raise ValueError("RESET_PASSWORD_URL is missing in .env")
    return read_csv_from_google_sheets(csv_url)
