"""
Filter the scraped JLL CSV:
1. Keep only English articles (URL contains /en-de/ or /en/)
2. Deduplicate (same URL or same content slug)
3. Remove false positives (not actually about housing/residential/German market)
"""

import csv
import io
import re
import sys
from urllib.parse import urlparse

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

INPUT = "jll_germany_insights.csv"
OUTPUT = "jll_germany_insights.csv"  # overwrite

# Articles that are NOT about housing/residential/investment despite matching keywords
FALSE_POSITIVE_TITLES = {
    "Pulse Real Estate Monthly Monitor: March 2025",
}

# Regions/countries that are NOT Germany-specific (for filtering non-German articles)
# An article that ONLY targets these (no Germany in geo) is a false positive
NON_GERMAN_GEO = {"england", "uk", "united kingdom", "sydney", "australia", "africa"}


def is_false_positive(title: str, description: str, geography: list[str],
                       property_types: list[str], url: str) -> bool:
    """Check if this article is a false positive — not about German residential market."""

    # Explicit false positives by title
    if title.strip() in FALSE_POSITIVE_TITLES:
        return True

    geo_set = {g.strip().lower() for g in geography}
    title_lower = title.lower()
    desc_lower = description.lower()
    all_text = f"{title_lower} {desc_lower}"

    # UK/England/Australia-specific articles with no Germany connection
    has_germany = "germany" in geo_set
    has_non_german = bool(geo_set & NON_GERMAN_GEO)
    if has_non_german and not has_germany:
        # Only global/regional articles are OK if they're clearly about housing
        is_global = "global" in geo_set or "emea" in geo_set
        is_housing_article = any(kw in all_text for kw in
                                 ["housing", "residential", "living", "multifamily",
                                  "pbsa", "student", "senior", "affordable"])
        if not is_global or not is_housing_article:
            return True

    return False


def is_english_url(url: str) -> bool:
    """Check if the URL points to an English-language page."""
    return "/en-de/" in url or "/en/" in url


def content_slug(url: str) -> str:
    """Extract the content slug from the URL to detect duplicates across languages."""
    path = urlparse(url).path.strip("/")
    # The slug is the last meaningful part, e.g. "germany-living" from
    # /en-de/insights/market-dynamics/germany-living
    parts = path.split("/")
    # Remove language prefix if present
    if parts and parts[0] in ("en-de", "de-de", "en", "de"):
        parts = parts[1:]
    return "/".join(parts)


def main():
    rows = []
    with open(INPUT, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            rows.append(row)

    print(f"Total rows: {len(rows)}")

    # Step 1: Filter to English only
    en_rows = [r for r in rows if is_english_url(r["url"])]
    print(f"After English filter: {len(en_rows)}")

    removed_lang = [r for r in rows if not is_english_url(r["url"])]
    print(f"  Removed German-language articles:")
    for r in removed_lang:
        print(f"    X [{r['title'][:60]}...] {r['url']}")

    # Step 2: Deduplicate by slug
    seen_slugs: dict[str, list[dict]] = {}
    for r in en_rows:
        slug = content_slug(r["url"])
        if slug not in seen_slugs:
            seen_slugs[slug] = []
        seen_slugs[slug].append(r)

    unique_rows = []
    removed_dupes = []
    for slug, group in seen_slugs.items():
        if len(group) == 1:
            unique_rows.append(group[0])
        else:
            # Keep the first one (they're the same content at different URLs)
            unique_rows.append(group[0])
            removed_dupes.extend(group[1:])

    dupes_removed = len(removed_dupes)
    print(f"\nAfter dedup by slug: {len(unique_rows)} ({dupes_removed} duplicates removed)")
    for r in removed_dupes:
        print(f"    X Dupe: [{r['title'][:60]}...] {r['url']}")

    # Step 3: Remove false positives
    final_rows = []
    false_positives = []
    for r in unique_rows:
        prop_types = [p.strip() for p in r["property_types"].split(";")] if r["property_types"] else []
        geo = [g.strip() for g in r["geography"].split(";")] if r["geography"] else []

        if is_false_positive(r["title"], r["description"], geo, prop_types, r["url"]):
            false_positives.append(r)
        else:
            final_rows.append(r)

    print(f"\nAfter false positive removal: {len(final_rows)} ({len(false_positives)} removed)")
    for r in false_positives:
        print(f"    X FP: [{r['title'][:60]}...] geo={r['geography']} reason={r['relevance_reason']}")

    # Write output
    fieldnames = list(rows[0].keys())
    with open(OUTPUT, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(final_rows)

    print(f"\n✅ Final output: {OUTPUT} ({len(final_rows)} articles)")

    # Summary
    print(f"\n{'='*60}")
    print("SUMMARY")
    print(f"{'='*60}")
    print(f"  Total original: {len(rows)}")
    print(f"  German removed: {len(removed_lang)}")
    print(f"  Duplicates removed: {dupes_removed}")
    print(f"  False positives removed: {len(false_positives)}")
    print(f"  Final articles: {len(final_rows)}")
    print(f"\n  Final articles:")
    for r in final_rows:
        has_pdf = " [PDF]" if r.get("pdf_url") else ""
        print(f"    [OK] {r['title'][:70]}{has_pdf}")


if __name__ == "__main__":
    main()
