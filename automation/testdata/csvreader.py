import csv
import io
import ssl
import certifi
import urllib.request


def clean(value):
    value = str(value or "").strip()

    if value.lower() in ("nan", "none"):
        return ""

    return value


def read_csv_data(url):

    if not url:
        raise ValueError("CSV URL is missing in .env")

    # Convert Google Sheets /edit URL to /export?format=csv automatically if needed
    if "/edit" in url:
        base_url = url.split("/edit")[0]
        gid = "0"
        if "gid=" in url:
            gid = url.split("gid=")[1].split("#")[0].split("&")[0]
        url = f"{base_url}/export?format=csv&gid={gid}"

    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    # Use trusted certificates from certifi
    ssl_context = ssl.create_default_context(
        cafile=certifi.where()
    )

    # Download CSV securely
    with urllib.request.urlopen(
        request,
        timeout=30,
        context=ssl_context
    ) as response:

        content = response.read().decode("utf-8-sig")

    # Skip title banner rows above the actual "TEST CASE" header row
    lines = content.splitlines()
    header_index = 0
    for idx, line in enumerate(lines):
        if "TEST CASE" in line.upper():
            header_index = idx
            break

    trimmed_content = "\n".join(lines[header_index:])
    reader = csv.DictReader(io.StringIO(trimmed_content))

    test_data = []

    for row in reader:

        cleaned_row = {
            clean(key).upper(): clean(value)
            for key, value in row.items()
            if key
        }

        if not any(cleaned_row.values()):
            continue

        # Skip any empty rows that don't have a TEST CASE ID
        if not cleaned_row.get("TEST CASE"):
            continue

        test_data.append(cleaned_row)

    if not test_data:
        raise ValueError("No test data found in CSV")

    return test_data