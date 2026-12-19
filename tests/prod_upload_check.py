"""Drive upload scenarios against a running production-compose stack (Traefik + read-only app).

    BASE_URL=https://127.0.0.1:18443 HOST=docchat.test ADMIN_PASSWORD=... \
        [DOCCHAT_REAL_PDF=/path/to/file.pdf] uv run python -m tests.prod_upload_check

Used by scripts/test-prod-uploads.sh. Exits non-zero if any scenario does not behave as expected.
"""

import html
import os
import re
import sys
import time
from pathlib import Path

import httpx

from tests.pdf_samples import MB, complex_page_pdf, image_only_pdf, many_pages_pdf, pad_to

BASE = os.environ.get("BASE_URL", "https://127.0.0.1:18443")
HOST = os.environ.get("HOST", "docchat.test")
REAL = os.environ.get("DOCCHAT_REAL_PDF")
failures: list[str] = []


def client() -> httpx.Client:
    # Local throwaway stack only: Traefik cannot obtain a real certificate for HOST, so it serves
    # its self-signed default. Refuse anything that is not a loopback address.
    if not BASE.startswith(("https://127.0.0.1:", "https://localhost:")):
        raise SystemExit("BASE_URL must point at the local test stack")
    return httpx.Client(
        base_url=BASE, headers={"Host": HOST}, verify=False, timeout=300, follow_redirects=False
    )


def flash(r: httpx.Response) -> str:
    m = re.search(r'class="flash (?:ok|error)"[^>]*>(.*?)</div>', r.text, re.S)
    if m:
        return html.unescape(m.group(1)).strip()
    try:
        return r.json().get("detail", "")
    except ValueError:
        return r.text.strip()[:120]


def check(name: str, r: httpx.Response, status: int, needle: str, seconds: float) -> None:
    msg = flash(r)
    ok = r.status_code == status and needle in msg
    print(f"{'PASS' if ok else 'FAIL'} {name}: HTTP {r.status_code} in {seconds:.1f}s | {msg}")
    if not ok:
        failures.append(f"{name}: expected {status} with {needle!r}")


def upload(c: httpx.Client, data: bytes, name: str = "doc.pdf"):
    t = time.monotonic()
    r = c.post("/ui/upload", files={"file": (name, data, "application/pdf")})
    return r, time.monotonic() - t


def main() -> int:
    admin = client()
    r = admin.post("/login", data={"password": os.environ["ADMIN_PASSWORD"]})
    assert r.status_code == 303, r.status_code
    complex_2mb = complex_page_pdf()
    five = pad_to(complex_page_pdf(), int(4.85 * MB))
    print(f"files: complex {len(complex_2mb) / MB:.2f} MB, ~5MB {len(five) / MB:.2f} MB")

    r, s = upload(admin, complex_2mb, "c.pdf")
    check("admin >1 MB PDF with complex page", r, 200, "Page 2 was skipped", s)
    r, s = upload(admin, five, "five.pdf")
    check("admin ~5 MB PDF with complex page", r, 200, "Page 2 was skipped", s)
    r, s = upload(admin, image_only_pdf(), "scan.pdf")
    check("admin scanned PDF", r, 422, "scanned or image-only", s)
    r, s = upload(admin, pad_to(complex_page_pdf(lines=10), int(10.5 * MB)), "big.pdf")
    check("admin 10.5 MB (app limit 10 MB)", r, 413, "the upload limit is 10 MB", s)
    r, s = upload(admin, pad_to(complex_page_pdf(lines=10), int(13 * MB)), "huge.pdf")
    print(
        f"INFO admin 13 MB (Traefik 12 MB limit): HTTP {r.status_code} body={r.text[:40]!r}"
        " (plain text from Traefik; app.js shows the friendly message)"
    )
    if r.status_code != 413:
        failures.append("traefik 413 expected")

    g = client()
    assert g.post("/guest/start").status_code == 303
    r, s = upload(g, many_pages_pdf(25), "long.pdf")
    check("guest 25 pages (limit 20)", r, 422, "has 25 pages; the limit is 20 pages", s)
    r, s = upload(g, image_only_pdf(), "scan.pdf")
    check("guest scanned PDF", r, 422, "scanned or image-only", s)
    r, s = upload(g, pad_to(complex_page_pdf(lines=10), int(5.3 * MB)), "big.pdf")
    check("guest 5.3 MB (limit 5 MB)", r, 413, "the upload limit is 5 MB", s)
    left = g.get("/guest/session").json()["uploads_remaining"]
    verdict = "PASS" if left == 2 else "FAIL"
    print(f"{verdict} guest quota after 3 rejected uploads: {left} of 2 left")
    if left != 2:
        failures.append("guest quota not refunded")
    r, s = upload(g, five, "five.pdf")
    check("guest ~5 MB PDF with complex page", r, 200, "Page 2 was skipped", s)

    if REAL:
        data = Path(REAL).read_bytes()
        r, s = upload(admin, data, "real.pdf")
        check(f"REAL file as admin ({len(data) / MB:.2f} MB)", r, 200, "was skipped", s)
        g2 = client()
        g2.post("/guest/start")
        r, s = upload(g2, data, "real.pdf")
        check("REAL file as guest", r, 422, "the limit is 20 pages", s)
    print(f"\n{'ALL PASSED' if not failures else 'FAILURES: ' + '; '.join(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    import warnings

    warnings.filterwarnings("ignore")
    sys.exit(main())
