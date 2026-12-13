from datetime import datetime, timezone
import re
from typing import Callable
from urllib.parse import urljoin
from bs4 import BeautifulSoup
import httpx

from src.config import EVE_BASE_WEB_URL, EVE_PATCH_NOTES_INDEX_URL, USER_AGENT
from src.database import MarketDatabase

BUFF_KEYWORDS = (
    "increased",
    "buff",
    "bonus",
    "reduced fitting",
    "reduced cpu",
    "reduced powergrid",
    "faster",
    "improved",
    "higher",
    "added",
    "new blueprint",
    "lp cost",
    "material requirement",
    "build cost",
)

NERF_KEYWORDS = (
    "decreased",
    "nerf",
    "reduced damage",
    "reduced shield",
    "reduced armor",
    "slower",
    "longer cooldown",
    "removed",
)


class PatchNotesScanner:
    """
    Checks CCP's official EVE Online patch notes index on every Sync ESI run,
    discovers the newest patch note link(s), matches EVE item/module names,
    and preserves the full surrounding patch note text without truncation.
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

    async def scan_recent_patches(self, max_articles: int = 5) -> list[dict]:
        self.progress_cb("Checking CCP patch notes index for new patch note links...")
        name_to_id = self.db.get_name_to_id_map()
        if not name_to_id:
            return []

        # Match specific modules, ships, charges, and structures (>= 6 chars, non-generic)
        candidates = {
            name: tid
            for name, tid in name_to_id.items()
            if len(name) >= 6 and not name.startswith("Blueprint")
        }
        sorted_names = sorted(candidates.keys(), key=len, reverse=True)

        found_catalysts: list[dict] = []
        async with httpx.AsyncClient(headers=self._headers(), follow_redirects=True, timeout=20.0) as client:
            article_links = await self._discover_patch_links(client, max_articles=max_articles)
            if not article_links:
                self.progress_cb("Patch notes index unreachable; keeping cached patch notes.")
                return []

            latest_url, latest_title = article_links[0]
            prev_url = self.db.get_meta("latest_patch_note_url", "")
            self.db.set_meta("latest_patch_note_url", latest_url)
            self.db.set_meta("latest_patch_note_title", latest_title)
            self.db.set_meta(
                "latest_patch_checked_utc",
                datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            )

            if prev_url and prev_url != latest_url:
                self.progress_cb(f"New patch notes detected: {latest_title} ({latest_url})")
            else:
                self.progress_cb(f"Verified latest patch notes: {latest_title}")

            for url, fallback_title in article_links:
                try:
                    resp = await client.get(url)
                    if resp.status_code != 200:
                        continue
                    soup = BeautifulSoup(resp.text, "html.parser")
                    title_el = soup.find(["h1", "title"])
                    title = (
                        " ".join(title_el.get_text(" ", strip=True).split())
                        if title_el
                        else fallback_title
                    )
                    date_str = self._extract_date(soup, resp.text)

                    # Extract structured blocks (list items, paragraphs, table rows) so full context is kept
                    blocks: list[str] = []
                    seen_blocks: set[str] = set()
                    for tag in soup.find_all(["li", "p", "tr"]):
                        txt = " ".join(tag.get_text(" ", strip=True).split())
                        if len(txt) < 12 or txt in seen_blocks:
                            continue
                        seen_blocks.add(txt)
                        blocks.append(txt)

                    full_text = "\n".join(blocks) if blocks else " ".join(soup.get_text(" ", strip=True).split())
                    full_lower = full_text.lower()

                    matched_in_article = 0
                    for item_name in sorted_names:
                        item_lower = item_name.lower()
                        if item_lower not in full_lower:
                            continue
                        if not re.search(rf"\b{re.escape(item_lower)}\b", full_lower):
                            continue

                        full_snippet = self._extract_full_block_snippet(blocks, full_text, item_name)
                        sentiment, mult = self._classify_sentiment(full_snippet)

                        found_catalysts.append(
                            {
                                "patch_title": title[:140],
                                "patch_date": date_str,
                                "patch_url": url,
                                "type_id": candidates[item_name],
                                "item_name": item_name,
                                "sentiment": sentiment,
                                "score_multiplier": mult,
                                "snippet": full_snippet,
                            }
                        )
                        matched_in_article += 1
                        if matched_in_article >= 35:
                            break
                except Exception:
                    continue

        if found_catalysts:
            self.db.replace_patch_catalysts(found_catalysts)
            self.progress_cb(f"Patch Notes scan complete: {len(found_catalysts)} item entries indexed.")
        return found_catalysts

    async def _discover_patch_links(
        self, client: httpx.AsyncClient, max_articles: int
    ) -> list[tuple[str, str]]:
        discovered: list[tuple[str, str]] = []
        seen_urls: set[str] = set()

        for index_url in (EVE_PATCH_NOTES_INDEX_URL, f"{EVE_BASE_WEB_URL}/news"):
            try:
                resp = await client.get(index_url)
                if resp.status_code != 200:
                    continue
                soup = BeautifulSoup(resp.text, "html.parser")
                for a in soup.find_all("a", href=True):
                    href = a["href"].strip()
                    text = " ".join(a.get_text(" ", strip=True).split())
                    if "/news/view/" in href and (
                        "patch-notes" in href.lower()
                        or "patch notes" in text.lower()
                        or "version" in href.lower()
                    ):
                        full_url = urljoin(EVE_BASE_WEB_URL, href)
                        if full_url in seen_urls:
                            continue
                        seen_urls.add(full_url)
                        label = text if len(text) > 5 else href.rsplit("/", 1)[-1].replace("-", " ").title()
                        discovered.append((full_url, label))
                        if len(discovered) >= max_articles:
                            return discovered
            except Exception:
                continue

        return discovered

    @staticmethod
    def _extract_date(soup: BeautifulSoup, raw_html: str) -> str:
        time_tag = soup.find("time")
        if time_tag and time_tag.get("datetime"):
            return str(time_tag["datetime"])[:10]
        m = re.search(r"(202\d-\d{2}-\d{2})", raw_html)
        if m:
            return m.group(1)
        return datetime.now(timezone.utc).date().isoformat()

    @staticmethod
    def _extract_full_block_snippet(blocks: list[str], fallback_text: str, item_name: str) -> str:
        """Returns the complete matching paragraph/bullet block(s) without truncation."""
        pattern = re.compile(rf"\b{re.escape(item_name)}\b", flags=re.IGNORECASE)
        matching_blocks: list[str] = []
        for idx, blk in enumerate(blocks):
            if pattern.search(blk):
                # Include preceding sub-header if short, plus the full matching block
                entry_parts = []
                if idx > 0 and len(blocks[idx - 1]) < 90 and blocks[idx - 1].endswith(":"):
                    entry_parts.append(blocks[idx - 1])
                entry_parts.append(blk)
                combined = "\n".join(entry_parts)
                if combined not in matching_blocks:
                    matching_blocks.append(combined)

        if matching_blocks:
            return "\n\n".join(matching_blocks)

        m = pattern.search(fallback_text)
        if not m:
            return f"Referenced in patch notes: {item_name}"
        start = max(0, m.start() - 350)
        end = min(len(fallback_text), m.end() + 450)
        return fallback_text[start:end].strip()

    @staticmethod
    def _classify_sentiment(snippet: str) -> tuple[str, float]:
        s_low = snippet.lower()
        buff_hits = sum(1 for k in BUFF_KEYWORDS if k in s_low)
        nerf_hits = sum(1 for k in NERF_KEYWORDS if k in s_low)

        if "blueprint" in s_low or "material" in s_low or "lp cost" in s_low or "build cost" in s_low:
            return "SUPPLY COST UP (BULLISH)", 1.22
        if buff_hits > nerf_hits:
            return "BUFF / DEMAND UP", 1.18
        if nerf_hits > buff_hits:
            return "NERF / DEMAND RISK", 0.85
        return "PATCH MENTION", 1.08