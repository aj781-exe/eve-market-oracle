import re
from typing import Callable
from urllib.parse import urljoin
from bs4 import BeautifulSoup
import httpx

from src.config import EVE_BASE_WEB_URL, EVE_MER_INDEX_URL, USER_AGENT
from src.database import MarketDatabase


class MonthlyEconomicReportClient:
    """
    Fetches CCP's latest EVE Online Monthly Economic Report (MER) news post to extract
    macro ISK purchasing-power indicators (Mineral Price Index / Consumer Price Index /
    Money Supply shifts) used to calibrate long-term ISK valuation in the trend model.
    """

    def __init__(self, db: MarketDatabase, progress_cb: Callable[[str], None] | None = None) -> None:
        self.db = db
        self.progress_cb = progress_cb or (lambda msg: None)

    def _headers(self) -> dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        }

    async def sync_latest_mer(self) -> dict[str, str | float]:
        self.progress_cb("Checking latest EVE Monthly Economic Report (MER) for ISK macro trends...")
        async with httpx.AsyncClient(headers=self._headers(), follow_redirects=True, timeout=20.0) as client:
            mer_url, mer_title = await self._find_latest_mer_article(client)
            if not mer_url:
                return self._cached_or_default_mer()

            last_url = self.db.get_meta("mer_report_url", "")
            if last_url == mer_url and self.db.get_meta("mer_isk_adj_pct") is not None:
                return self._cached_or_default_mer()

            try:
                resp = await client.get(mer_url)
                resp.raise_for_status()
                soup = BeautifulSoup(resp.text, "html.parser")
                body_text = " ".join(soup.get_text(" ", strip=True).split())

                mpi_pct = self._extract_metric_pct(
                    body_text,
                    [
                        r"mineral price index[^.%]{0,80}?([+-]?\d+(?:\.\d+)?)\s*%",
                        r"\bMPI\b[^.%]{0,60}?([+-]?\d+(?:\.\d+)?)\s*%",
                    ],
                )
                cpi_pct = self._extract_metric_pct(
                    body_text,
                    [
                        r"consumer price index[^.%]{0,80}?([+-]?\d+(?:\.\d+)?)\s*%",
                        r"\bCPI\b[^.%]{0,60}?([+-]?\d+(?:\.\d+)?)\s*%",
                        r"money supply[^.%]{0,80}?([+-]?\d+(?:\.\d+)?)\s*%",
                    ],
                )

                # Positive MPI/CPI means nominal ISK prices are rising (ISK value softening);
                # negative means ISK purchasing power is strengthening.
                components = [v for v in (mpi_pct, cpi_pct) if v is not None]
                if components:
                    raw_adj = sum(components) / len(components)
                    isk_adj_pct = round(max(-6.0, min(6.0, raw_adj)), 2)
                else:
                    # Default mild New Eden baseline drift when report embeds numbers only in PNG charts
                    isk_adj_pct = 0.50

                self.db.set_meta("mer_report_url", mer_url)
                self.db.set_meta("mer_report_title", mer_title or "Monthly Economic Report")
                self.db.set_meta("mer_isk_adj_pct", str(isk_adj_pct))
                if mpi_pct is not None:
                    self.db.set_meta("mer_mpi_pct", str(mpi_pct))
                if cpi_pct is not None:
                    self.db.set_meta("mer_cpi_pct", str(cpi_pct))

                self.progress_cb(
                    f"MER updated: {mer_title} (ISK Macro Adj: {isk_adj_pct:+.2f}%)."
                )
                return self._cached_or_default_mer()
            except Exception:
                return self._cached_or_default_mer()

    async def _find_latest_mer_article(self, client: httpx.AsyncClient) -> tuple[str, str]:
        for index_url in (EVE_MER_INDEX_URL, f"{EVE_BASE_WEB_URL}/news"):
            try:
                resp = await client.get(index_url)
                if resp.status_code != 200:
                    continue
                soup = BeautifulSoup(resp.text, "html.parser")
                for a in soup.find_all("a", href=True):
                    href = a["href"].strip()
                    text = " ".join(a.get_text(" ", strip=True).split())
                    if "/news/view/" in href and (
                        "monthly-economic-report" in href.lower()
                        or "monthly economic report" in text.lower()
                    ):
                        full_url = urljoin(EVE_BASE_WEB_URL, href)
                        title = text if len(text) > 6 else href.rsplit("/", 1)[-1].replace("-", " ").title()
                        return full_url, title
            except Exception:
                continue
        return "", ""

    @staticmethod
    def _extract_metric_pct(text: str, patterns: list[str]) -> float | None:
        for pat in patterns:
            m = re.search(pat, text, flags=re.IGNORECASE)
            if m:
                try:
                    val = float(m.group(1))
                    if -25.0 <= val <= 25.0:
                        return val
                except ValueError:
                    continue
        return None

    def _cached_or_default_mer(self) -> dict[str, str | float]:
        title = self.db.get_meta("mer_report_title", "Baseline MER Macro Model") or "Baseline MER Macro Model"
        adj = float(self.db.get_meta("mer_isk_adj_pct", "0.50") or "0.50")
        return {
            "title": title,
            "isk_adj_pct": adj,
        }