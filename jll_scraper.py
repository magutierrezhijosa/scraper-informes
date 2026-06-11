"""
JLL Germany Insights Scraper
----------------------------
Extracts public reports about housing, rentals, real estate investment,
and the German residential market from JLL's trends and insights portal.

Uses JLL's internal search API directly (no browser needed) with pagination
to collect all matching content, then optionally inspects individual articles
for PDF download links.

Output: CSV file with all collected data.
"""

import csv
import json
import logging
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin

import requests

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

API_URL = "https://www.jll.com/api/search/template"
API_HEADERS = {
    "Content-Type": "application/json",
    "subscription-key": "8f6a4de5b0144673acaa89b03aac035e",
    "authorization": "TBD",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Referer": "https://www.jll.com/en-de/insights",
}

PAGE_SIZE = 100  # Max items per API request
MAX_WORKERS = 5  # Concurrent article inspections
REQUEST_DELAY = 0.5  # Seconds between paginated requests

# Keywords to identify relevant content (housing, residential, German market)
RELEVANT_PROPERTY_TYPES = {
    "Living and multifamily",
    "Student housing",
    "Seniors housing",
    "Affordable housing",
    "Residential",
}

RELEVANT_TOPICS = {
    "Capital flows",
    "Investment",
    "Cities",
    "Economics",
    "Market dynamics",
    "Occupier trends",
    "Outlook",
}

GERMAN_CITIES = {
    "Berlin", "Munich", "Frankfurt", "Hamburg", "Cologne", "Dusseldorf",
    "Stuttgart", "Leipzig", "Hanover", "Nuremberg", "Bremen", "Dresden",
    "Bonn", "Mannheim", "Essen", "Dortmund",
}

# Search terms for titles/descriptions that indicate relevance
RELEVANCE_KEYWORDS = [
    "housing", "residential", "rental", "apartment", "living", "multifamily",
    "wohnungsmarkt", "wohnen", "miet", "immobilien", "investment",
    "capital market", "real estate market", "property market",
    "vivienda", "alquiler", "residencial",
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class JLLArticle:
    title: str
    description: str
    content_type: str
    url: str
    date_published: Optional[str]
    date_modified: Optional[str]
    property_types: list = field(default_factory=list)
    topics: list = field(default_factory=list)
    services: list = field(default_factory=list)
    industries: list = field(default_factory=list)
    audiences: list = field(default_factory=list)
    geography: list = field(default_factory=list)
    location_relevance: str = ""
    image_url: str = ""
    pdf_url: Optional[str] = None
    relevance_reason: str = ""


# ---------------------------------------------------------------------------
# API client
# ---------------------------------------------------------------------------

def query_jll_api(
    size: int = 0,
    from_: int = 0,
    content_types: list = None,
    property_types: list = None,
    topics: list = None,
    locations: list = None,
    countries: list = None,
    language: str = "en-GB",
) -> dict:
    """Query the JLL search API with the given filters."""
    if content_types is None:
        content_types = ["Insight", "Guide", "Report"]
    if countries is None:
        countries = ["Germany"]

    payload = {
        "id": "jll_dynamic_list_search_template_v2",
        "params": {
            "size": size,
            "from": from_,
            "countries": countries,
            "geography": [],
            "language": language,
            "includeGlobalPeople": False,
            "propertyTypes": property_types or [],
            "topics": topics or [],
            "series": [],
            "industries": [],
            "audiences": [],
            "locations": locations or [],
            "services": [],
            "contentType": content_types,
            "newsTypes": [],
            "products": [],
        },
    }

    resp = requests.post(API_URL, json=payload, headers=API_HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.json()


def parse_article(hit: dict) -> JLLArticle:
    """Parse a single API hit into a JLLArticle."""
    src = hit.get("_source", {})
    return JLLArticle(
        title=src.get("title", ""),
        description=src.get("description", src.get("subTitle", "")),
        content_type=src.get("contentType", ""),
        url=src.get("pageUrl", ""),
        date_published=src.get("datePublished", ""),
        date_modified=src.get("dateModified", ""),
        property_types=src.get("propertyTypes", []),
        topics=src.get("topics", []),
        services=src.get("services", []),
        industries=src.get("industries", []),
        audiences=src.get("audiences", []),
        geography=src.get("geography", []),
        location_relevance=src.get("locationRelevance", ""),
        image_url=src.get("imageUrl", ""),
    )


def fetch_all_results(
    property_types: list = None,
    topics: list = None,
    locations: list = None,
    content_types: list = None,
    countries: list = None,
    language: str = "en-GB",
) -> list[JLLArticle]:
    """
    Fetch ALL results matching the given filters, handling pagination.
    """
    all_articles = []

    # First, get total count
    data = query_jll_api(
        size=0,
        from_=0,
        property_types=property_types,
        topics=topics,
        locations=locations,
        content_types=content_types,
        countries=countries,
        language=language,
    )
    hits_container = data.get("hits", {})
    total = hits_container.get("total", {}).get("value", 0) if isinstance(hits_container, dict) else 0

    if total == 0:
        return []

    log.info(f"Found {total} total results")

    # Fetch in pages
    for offset in range(0, total, PAGE_SIZE):
        actual_size = min(PAGE_SIZE, total - offset)
        log.info(f"  Fetching results {offset + 1} to {offset + actual_size}...")

        data = query_jll_api(
            size=actual_size,
            from_=offset,
            property_types=property_types,
            topics=topics,
            locations=locations,
            content_types=content_types,
            countries=countries,
            language=language,
        )
        hits_container = data.get("hits", {})
        hits_list = hits_container.get("hits", []) if isinstance(hits_container, dict) else []

        for hit in hits_list:
            article = parse_article(hit)
            all_articles.append(article)

        time.sleep(REQUEST_DELAY)

    return all_articles


# ---------------------------------------------------------------------------
# Relevance filtering
# ---------------------------------------------------------------------------

def is_relevant(article: JLLArticle) -> tuple[bool, str]:
    """
    Determine if an article is relevant to our target topics
    (housing, rentals, investment, German residential market).

    Returns (is_relevant, reason_string).
    """
    reasons = []

    title_lower = article.title.lower()
    desc_lower = article.description.lower()
    all_text = f"{title_lower} {desc_lower}"

    # Property types (normalised)
    property_types_lower = set(p.lower() for p in article.property_types)
    target_pt = set(p.lower() for p in RELEVANT_PROPERTY_TYPES)
    has_residential_pt = bool(property_types_lower & target_pt)

    # German geography check
    geo_set = set(g.lower() for g in article.geography)
    is_german = (
        "germany" in geo_set
        or article.location_relevance.lower() == "germany"
        or any(city.lower() in geo_set for city in GERMAN_CITIES)
    )

    # Topics
    article_topics = set(t.lower() for t in article.topics)
    target_topics = set(t.lower() for t in RELEVANT_TOPICS)
    matched_topics = article_topics & target_topics

    # Residential keywords
    residential_kw = {"housing", "residential", "rental", "apartment",
                      "living", "multifamily", "pbsa", "student housing",
                      "senior", "affordable housing", "wohnungsmarkt",
                      "wohnen", "miet", "coliving", "co-living",
                      "vivienda", "alquiler"}
    matched_kw = set()
    for kw in residential_kw:
        if kw in all_text:
            matched_kw.add(kw)

    # Exclude pure office/industrial/retail articles UNLESS they mention
    # residential topics or the German financing market
    pure_commercial_pt = {"office", "industrial and logistics", "retail",
                          "data center property", "data centers property",
                          "land", "lab", "healthcare property"}
    has_only_commercial = (
        property_types_lower
        and property_types_lower.issubset(pure_commercial_pt)
        and not has_residential_pt
    )

    # ---- Decision logic ----

    # CASE 1: Residential property type → always relevant
    if has_residential_pt:
        matched = property_types_lower & target_pt
        reasons.append(f"property_type:{','.join(matched)}")
        if is_german:
            reasons.append("geo:Germany")
        if matched_kw:
            reasons.append(f"kw:{','.join(sorted(matched_kw)[:3])}")
        return True, "; ".join(reasons)

    # CASE 2: Only commercial property types → require strong German + residential signal
    if has_only_commercial:
        if is_german and matched_kw:
            reasons.append(f"geo:Germany")
            reasons.append(f"kw:{','.join(sorted(matched_kw)[:3])}")
            return True, "; ".join(reasons)
        # German financing reports that cover residential too
        if is_german and matched_topics and "difi" in all_text:
            reasons.append("geo:Germany")
            reasons.append("difi_report")
            return True, "; ".join(reasons)
        return False, ""

    # CASE 3: No property types listed → rely on German + residential keywords
    if not property_types_lower:
        if is_german and matched_kw:
            reasons.append("geo:Germany")
            reasons.append(f"kw:{','.join(sorted(matched_kw)[:3])}")
            return True, "; ".join(reasons)
        if matched_kw and matched_topics:
            reasons.append(f"kw:{','.join(sorted(matched_kw)[:3])}")
            return True, "; ".join(reasons)
        return False, ""

    # CASE 4: Mixed or other property types
    if is_german:
        reasons.append("geo:Germany")
        return True, "; ".join(reasons)
    if matched_topics and matched_kw:
        reasons.append(f"topics:{','.join(matched_topics)}")
        reasons.append(f"kw:{','.join(sorted(matched_kw)[:3])}")
        return True, "; ".join(reasons)

    return False, ""


# ---------------------------------------------------------------------------
# PDF detection on individual article pages
# ---------------------------------------------------------------------------

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
})


def check_pdf_on_page(article: JLLArticle) -> JLLArticle:
    """
    Visit the article page and look for PDF download links.
    """
    if not article.url:
        return article

    try:
        resp = SESSION.get(article.url, timeout=15)
        resp.raise_for_status()
        html = resp.text

        # Look for PDF links
        pdf_patterns = [
            r'href=["\']([^"\']+\.pdf[^"\']*)["\']',
            r'href=["\']([^"\']+/content/dam/[^"\']+)["\']',
        ]

        for pattern in pdf_patterns:
            matches = re.findall(pattern, html, re.IGNORECASE)
            for match in matches:
                full_url = urljoin(article.url, match)
                # Filter for report/PDF-like URLs
                if ".pdf" in full_url.lower() or "/content/dam/" in full_url:
                    article.pdf_url = full_url.split("?")[0]  # clean URL
                    break
            if article.pdf_url:
                break

        if not article.pdf_url:
            # Also check for download buttons/links with "PDF", "Download", "Report" text
            download_patterns = [
                r'<a[^>]*href=["\']([^"\']+)["\'][^>]*>[^<]*(?:PDF|Download|Descargar|Report)[^<]*</a>',
                r'<a[^>]*>[^<]*(?:PDF|Download|Descargar|Report)[^<]*</a>[^<]*<a[^>]*href=["\']([^"\']+)["\']',
            ]
            for pattern in download_patterns:
                matches = re.findall(pattern, html, re.IGNORECASE | re.DOTALL)
                for match in matches:
                    full_url = urljoin(article.url, match)
                    article.pdf_url = full_url
                    break
                if article.pdf_url:
                    break

    except Exception as e:
        log.debug(f"  Could not check PDF for {article.title}: {e}")

    return article


# ---------------------------------------------------------------------------
# CSV export
# ---------------------------------------------------------------------------

CSV_FIELDS = [
    "title",
    "description",
    "content_type",
    "url",
    "date_published",
    "date_modified",
    "property_types",
    "topics",
    "services",
    "industries",
    "audiences",
    "geography",
    "location_relevance",
    "image_url",
    "pdf_url",
    "relevance_reason",
]


def write_csv(articles: list[JLLArticle], filepath: str):
    """Write articles to a CSV file."""
    with open(filepath, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for article in articles:
            row = asdict(article)
            # Convert lists to semicolon-separated strings
            for key in ["property_types", "topics", "services", "industries", "audiences", "geography"]:
                if isinstance(row.get(key), list):
                    row[key] = "; ".join(row[key])
            writer.writerow(row)
    log.info(f"CSV saved: {filepath} ({len(articles)} articles)")


# ---------------------------------------------------------------------------
# Main scraper logic
# ---------------------------------------------------------------------------

def collect_articles() -> list[JLLArticle]:
    """
    Collect all potentially relevant articles using multiple API queries
    to ensure good coverage, then deduplicate and filter.
    """
    log.info("=" * 60)
    log.info("JLL Germany Insights Scraper")
    log.info("=" * 60)

    all_articles: dict[str, JLLArticle] = {}  # URL -> article (dedup)

    # Strategy 1: Fetch by property type (Living, Student housing, etc.)
    log.info("\n[Strategy 1] Fetching by residential property types...")
    for lang in ("en-GB", "de-DE"):
        log.info(f"  Language: {lang}")
        for pt in sorted(RELEVANT_PROPERTY_TYPES):
            articles = fetch_all_results(property_types=[pt], language=lang)
            log.info(f"    {pt}: {len(articles)} articles")
            for a in articles:
                if a.url not in all_articles:
                    a.relevance_reason = f"property_type:{pt}"
                    all_articles[a.url] = a

    # Strategy 2: Fetch by German location + relevant topics
    log.info("\n[Strategy 2] Fetching by German cities + relevant topics...")
    article_urls_before = len(all_articles)
    german_locations = list(GERMAN_CITIES)
    for lang in ("en-GB", "de-DE"):
        for topic in sorted(RELEVANT_TOPICS):
            articles = fetch_all_results(
                topics=[topic],
                locations=german_locations,
                language=lang,
            )
            log.info(f"  [{lang}] Topic '{topic}': {len(articles)} new articles in German cities")
            for a in articles:
                if a.url not in all_articles:
                    relevant, reason = is_relevant(a)
                    if relevant:
                        a.relevance_reason = reason or f"topic:{topic}+german_location"
                        all_articles[a.url] = a

    log.info(f"\n  +{len(all_articles) - article_urls_before} from Strategy 2")

    # Strategy 3: Fetch by Germany geography + investment/economics topics
    log.info("\n[Strategy 3] Fetching Germany-wide investment content...")
    for lang in ("en-GB", "de-DE"):
        articles = fetch_all_results(
            topics=["Capital flows", "Investment", "Economics", "Market dynamics"],
            locations=["Germany"],
            language=lang,
        )
        log.info(f"  [{lang}] Germany-wide: {len(articles)} results")
        for a in articles:
            if a.url not in all_articles:
                relevant, reason = is_relevant(a)
                if relevant:
                    a.relevance_reason = reason or "germany+investment"
                    all_articles[a.url] = a

    # Apply fallback relevance filter
    log.info(f"\n[Filtering] Applying relevance filter...")
    total_collected = len(all_articles)
    relevant_articles = []
    for a in all_articles.values():
        relevant, reason = is_relevant(a)
        if relevant:
            a.relevance_reason = reason
            relevant_articles.append(a)

    log.info(f"  {len(relevant_articles)} / {total_collected} passed relevance filter")

    return relevant_articles


def inspect_for_pdfs(articles: list[JLLArticle]) -> list[JLLArticle]:
    """
    Visit individual article pages to check for PDF download links.
    Runs concurrently to speed things up.
    """
    # Check a sample first to understand what's available
    log.info("\n[PDF Check] Inspecting article pages for PDF downloads...")
    log.info(f"  Checking {len(articles)} articles (concurrent, {MAX_WORKERS} workers)")

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = {executor.submit(check_pdf_on_page, a): a for a in articles}
        completed = 0
        for future in as_completed(futures):
            completed += 1
            if completed % 10 == 0 or completed == len(articles):
                log.info(f"  Progress: {completed}/{len(articles)}")

    pdf_count = sum(1 for a in articles if a.pdf_url)
    log.info(f"  Articles with PDF links: {pdf_count}")

    return articles


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    log.info("JLL Germany Insights Scraper v1.0")
    log.info("Target: housing, rentals, investment, German residential market\n")

    # Phase 1: Collect articles from API
    log.info("Phase 1: Collecting articles...")
    articles = collect_articles()

    if not articles:
        log.warning("No relevant articles found!")
        sys.exit(1)

    # Phase 2: Inspect for PDFs (only relevant ones to save time)
    log.info(f"\nPhase 2: Checking for PDF downloads...")
    articles = inspect_for_pdfs(articles)

    # Phase 3: Sort by date (newest first)
    def sort_key(a):
        if a.date_published:
            try:
                dt = datetime.fromisoformat(a.date_published.replace("Z", "+00:00"))
                # Make timezone-naive for comparison
                if dt.tzinfo is not None:
                    dt = dt.replace(tzinfo=None)
                return dt
            except:
                pass
        return datetime.min

    articles.sort(key=sort_key, reverse=True)

    # Phase 4: Save to CSV
    csv_path = "jll_germany_insights.csv"
    write_csv(articles, csv_path)

    # Summary
    log.info("\n" + "=" * 60)
    log.info("SUMMARY")
    log.info("=" * 60)
    log.info(f"Total relevant articles: {len(articles)}")
    log.info(f"By property type:")
    pt_counts = {}
    for a in articles:
        for pt in a.property_types:
            pt_counts[pt] = pt_counts.get(pt, 0) + 1
    for pt, count in sorted(pt_counts.items(), key=lambda x: -x[1]):
        log.info(f"  {pt}: {count}")

    log.info(f"\nArticles with PDF link: {sum(1 for a in articles if a.pdf_url)}")
    log.info(f"\nOutput: {csv_path}")

    # Print first few articles
    log.info(f"\nFirst 10 articles:")
    for a in articles[:10]:
        log.info(f"  [{a.content_type}] {a.title}")
        log.info(f"    URL: {a.url}")
        log.info(f"    Date: {a.date_published or 'N/A'}")
        log.info(f"    Reason: {a.relevance_reason}")
        if a.pdf_url:
            log.info(f"    PDF: {a.pdf_url}")
        log.info("")

    log.info(f"\nDone! All data saved to {csv_path}")


if __name__ == "__main__":
    main()
