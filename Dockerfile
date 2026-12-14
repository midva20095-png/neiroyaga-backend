FROM python:3.12-bookworm
WORKDIR /app
RUN pip install --no-cache-dir playwright==1.56.0 fastapi asyncpg httpx Pillow && python -m playwright install --with-deps chromium
COPY admin_panel.html test_admin_browser.py test_admin_news_browser.py site_news.py test_site_news.py news_live_probe.py ./
RUN python news_live_probe.py
RUN python -m unittest test_site_news.Validation && python test_admin_news_browser.py
CMD ["python","-c","print('NEWS EDITOR ACCEPTANCE PASS')"]
