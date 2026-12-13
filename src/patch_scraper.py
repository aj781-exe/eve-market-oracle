import re
from typing import Callable
import httpx
from bs4 import BeautifulSoup

from src.config import EVE_BASE_WEB_URL, EVE_PATCH_NOTES_INDEX_URL, USER_AGENT
from src.database import MarketDatabase

BUFF_KEYWORDS = (
    "increased",
    "buff",
    "bonus",
    "reduced cpu",
    "reduced powergrid",
    "lp store costs",
    "lp cost",
    "decreased the drop rate",
    "reduced the drop rate",
    "added new",
    "extended the line",
    "damage",
    "optimal range",
    "resistance",
)

NERF_KEYWORDS = (
    "decreased",
    "nerf",
    "reduced damage",
    "reduced range",
    "increased cpu",
    "increased powergrid",
    "increased the drop rate",
    "removed",
)


class PatchNotesScanner:
    """Scrapes EVE Online patch notes and maps item/module mentions to market catalysts."""

    def __init__(
        self,
        db: MarketDatabase,
        progress_cb: Callable[[str], None] | None = None,
    ) -> None:
        self.db = db
        self.progress_cb = progress_cb or (lambda msg: None)

    async def scan_recent_patches(self, max_articles: int = 4) -> list[dict]:
        name_to_id = self.db.get_name_to_id_map()
        if not name_to_id:
            return []

        # Filter to substantive item/ship/module names (avoid short generic words)
        valid_names = [n for n in name_to_id.keys() if len(n) >= 7 and not n.isdigit()]
        # Sort longest first so multi-word module names match before substrings
        valid_names.sort(key=len, reverse=True)

        headers = {"User-Agent": USER_AGENT}
        catalysts: list[dict] = []

        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=25.0) as client:
            self.progress_cb("Fetching EVE Online patch notes index...")
            resp = await client.get(EVE_PATCH_NOTES_INDEX_URL)
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "html.parser")

            article_links: list[tuple[str, str]] = []
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if "/news/view/patch-notes" in href or "/news/view/" in href and "patch" in href.lower():
                    full_url = href if href.startswith("http") else f"{EVE_BASE_WEB_URL}{href}"
                    title = a.get_text(" ", strip=True) or full_url.rsplit("/", 1)[-1]
                    if full_url not in [u for _, u in article_links]:
                        article_links.append((title[:90], full_url))
                if len(article_links) >= max_articles:
                    break

            for title, url in article_links:
                self.progress_cb(f"Parsing patch notes: {title}...")
                try:
                    art_resp = await client.get(url)
                    art_resp.raise_for_status()
                except Exception:
                    continue

                art_soup = BeautifulSoup(art_resp.text, "html.parser")
                time_tag = art_soup.find("time")
                patch_date = (
                    time_tag.get_text(strip=True)[:10]
                    if time_tag
                    else "Recent"
                )

                # Extract bullet points and paragraphs
                blocks = [
                    el.get_text(" ", strip=True)
                    for el in art_soup.find_all(["li", "p"])
                    if len(el.get_text(strip=True)) > 20
                ]

                seen_in_article: set[int] = set()
                for block in blocks:
                    block_lower = block.lower()
                    for item_name in valid_names:
                        if item_name in block:
                            tid = name_to_id[item_name]
                            if tid in seen_in_article:
                                continue
                            # Verify word boundary so partial words don't trigger false positives
                            if not re.search(rf"\b{re.escape(item_name)}\b", block):
                                continue

                            seen_in_article.add(tid)
                            sentiment, mult = self._classify_impact(block_lower)
                            catalysts.append(
                                {
                                    "patch_title": title,
                                    "patch_date": patch_date,
                                    "patch_url": url,
                                    "type_id": tid,
                                    "item_name": item_name,
                                    "sentiment": sentiment,
                                    "score_multiplier": mult,
                                    "snippet": block[:260],
                                }
                            )

        if catalysts:
            self.db.replace_patch_catalysts(catalysts)
        self.progress_cb(f"Patch scanner identified {len(catalysts)} item catalysts.")
        return catalysts

    @staticmethod
    def _classify_impact(text_lower: str) -> tuple[str, float]:
        buff_hits = sum(1 for kw in BUFF_KEYWORDS if kw in text_lower)
        nerf_hits = sum(1 for kw in NERF_KEYWORDS if kw in text_lower)
        if "lp store" in text_lower or "blueprint" in text_lower or "drop rate" in text_lower:
            if "increased" in text_lower and ("lp" in text_lower or "cost" in text_lower):
                return "SUPPLY COST UP (BULLISH)", 1.25
            if "decreased" in text_lower and "drop rate" in text_lower:
                return "DROP RATE CUT (BULLISH)", 1.30
        if buff_hits > nerf_hits:
            return "BUFF / META DEMAND UP", 1.20
        if nerf_hits > buff_hits:
            return "NERF / DEMAND RISK", 0.85
        return "PATCH MENTION", 1.08