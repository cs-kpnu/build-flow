"""
Знімає скріншоти головних екранів для README з демо-даними (seed_data).

Запуск (сервер уже працює на http://127.0.0.1:8000 з даними seed_data):
    pip install playwright && python -m playwright install chromium
    python scripts/take_screenshots.py [папка]   # за замовчуванням docs/screenshots
"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8000"
ARGS = [a for a in sys.argv[1:] if not a.startswith("--")]
OUT = Path(ARGS[0] if ARGS else "docs/screenshots")

# Демо-облікові записи з seed_data
MANAGER = ("admin", "demo12345")
FOREMAN = ("demo_foreman_1", "demo12345")

DESKTOP_PAGES = [
    ("01_login.png", "/accounts/login/", False),
    ("02_manager_dashboard.png", "/manager/dashboard/", True),
    ("03_order_list.png", "/manager/orders/", True),
    ("04_order_detail.png", "__latest_order__", True),
    ("05_warehouse_stock.png", "/warehouse/1/", True),
    ("06_project_dashboard.png", "/dashboard/project/", True),
]


def login(page, creds):
    page.goto(f"{BASE}/accounts/login/")
    page.fill("input[name=username]", creds[0])
    page.fill("input[name=password]", creds[1])
    page.locator("form button[type=submit], form input[type=submit]").first.click()
    page.wait_for_load_state("networkidle")


def latest_order_url(page):
    page.goto(f"{BASE}/manager/orders/")
    link = page.locator("a[href*='/manager/order/']").first
    return link.get_attribute("href")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()

        ctx = browser.new_context(
            viewport={"width": 1440, "height": 900}, locale="uk-UA"
        )
        page = ctx.new_page()
        page.goto(f"{BASE}/accounts/login/")
        page.wait_for_load_state("networkidle")
        page.screenshot(path=str(OUT / DESKTOP_PAGES[0][0]))
        login(page, MANAGER)
        for name, url, _ in DESKTOP_PAGES[1:]:
            if url == "__latest_order__":
                url = latest_order_url(page)
            page.goto(BASE + url if url.startswith("/") else url)
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(1200)  # анімації графіків Chart.js
            page.screenshot(path=str(OUT / name))
        ctx.close()

        # Мобільний вигляд прораба
        mctx = browser.new_context(
            viewport={"width": 390, "height": 844},
            device_scale_factor=2,
            is_mobile=True,
            has_touch=True,
            locale="uk-UA",
        )
        mpage = mctx.new_page()
        login(mpage, FOREMAN)
        mpage.goto(f"{BASE}/foreman/storage/")
        mpage.wait_for_load_state("networkidle")
        mpage.wait_for_timeout(800)
        mpage.screenshot(path=str(OUT / "08_mobile_foreman.png"))
        if "--debug-overflow" in sys.argv:
            wide = mpage.evaluate("""() => {
                const vw = document.documentElement.clientWidth, out = [];
                for (const el of document.querySelectorAll('body *')) {
                    const r = el.getBoundingClientRect();
                    if (r.right > vw + 1 && r.width > 0) out.push(
                        el.tagName + '#' + el.id + '.' + String(el.className).slice(0, 60) + ' w=' + Math.round(r.width) + ' right=' + Math.round(r.right));
                }
                return [vw, document.documentElement.scrollWidth, out.slice(0, 25)];
            }""")
            print("OVERFLOW", wide)
        mctx.close()
        browser.close()
    print("Saved to", OUT)


if __name__ == "__main__":
    main()
