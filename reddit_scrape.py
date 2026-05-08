#!/usr/bin/env python3
"""
Reddit Search Research Tool

Features:
- Search all Reddit or a specific subreddit
- Fetch more than 100 results using pagination
- Save results to CSV and/or JSON
- Optional top comment fetching
- Retry handling for 429 and 5xx responses
- Custom User-Agent support
- Filters by score, comments, NSFW, locked posts, etc.
- Keyword and pain-point tagging
- Simple research summary in terminal
- Automated default mode if no CLI arguments are passed

Install:
    pip install requests tqdm

Examples:
    python reddit_search_tool.py --query "vimeo alternative" --subreddit vimeo --limit 100

    python reddit_search_tool.py \
      --query "video hosting" \
      --sort relevance \
      --time month \
      --limit 250 \
      --output reddit_research \
      --formats csv json \
      --include-comments \
      --top-comments-limit 3

    python reddit_search_tool.py \
      --query "Vimeo expensive OR Vimeo pricing" \
      --min-comments 5 \
      --min-score 2 \
      --exclude-nsfw
"""

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, asdict
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

try:
    from tqdm import tqdm
except ImportError:
    tqdm = None


# ----------------------------
# Configuration
# ----------------------------

VALID_SORTS = {"relevance", "hot", "top", "new", "comments"}
VALID_TIME_FILTERS = {"hour", "day", "week", "month", "year", "all"}
AUTOMATED_KEYWORD = "vimeo"
PROCESSED_POSTS_FILE = "processed_posts.json"

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)

DEFAULT_USER_AGENT = os.getenv("REDDIT_USER_AGENT") or BROWSER_USER_AGENT

BROWSER_HEADERS = {
    "User-Agent": DEFAULT_USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
    "Referer": "https://www.reddit.com/",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "same-origin",
    "Upgrade-Insecure-Requests": "1",
}

PAIN_KEYWORDS = {
    "pricing": [
        "expensive", "price", "pricing", "cost", "costly", "budget",
        "paywall", "billing", "invoice", "subscription", "plan", "limit"
    ],
    "performance": [
        "slow", "buffer", "buffering", "lag", "loading", "latency",
        "playback", "quality", "stream", "cdn", "delivery"
    ],
    "privacy_security": [
        "private", "password", "secure", "security", "drm", "piracy",
        "protected", "download", "watermark", "token", "signed url",
        "domain restriction"
    ],
    "customization": [
        "custom player", "branding", "white label", "embed", "player",
        "logo", "controls", "theme"
    ],
    "analytics": [
        "analytics", "views", "heatmap", "engagement", "tracking",
        "audience", "metrics", "conversion"
    ],
    "migration": [
        "alternative", "switch", "migrate", "migration", "move from",
        "replace", "leaving"
    ],
    "support": [
        "support", "help", "ticket", "response", "customer service",
        "contact", "human support"
    ],
    "ai_features": [
        "subtitle", "subtitles", "caption", "captions", "transcript",
        "translation", "translate", "chapters", "ai"
    ]
}


# ----------------------------
# Data Models
# ----------------------------

@dataclass
class RedditPost:
    id: str
    title: str
    subreddit: str
    author: str
    score: int
    upvote_ratio: Optional[float]
    num_comments: int
    created_utc: str
    created_timestamp: float
    post_url: str
    reddit_url: str
    selftext: str
    selftext_preview: str
    flair: str
    domain: str
    is_self: bool
    is_video: bool
    over_18: bool
    spoiler: bool
    locked: bool
    stickied: bool
    permalink: str
    query: str
    matched_pain_points: str
    top_comments: str = ""


# ----------------------------
# Helpers
# ----------------------------

def utc_from_timestamp(timestamp: float) -> str:
    if not timestamp:
        return ""
    return dt.datetime.fromtimestamp(timestamp, tz=dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def normalize_space(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def truncate(text: str, max_chars: int = 300) -> str:
    text = normalize_space(text)
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 3].rstrip() + "..."


def safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return default


def parse_date(date_str: Optional[str]) -> Optional[dt.datetime]:
    """
    Accepts YYYY-MM-DD and returns UTC datetime.
    """
    if not date_str:
        return None

    try:
        return dt.datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
    except ValueError:
        raise argparse.ArgumentTypeError("Date must be in YYYY-MM-DD format")


def timestamp_in_range(
    timestamp: float,
    after_date: Optional[dt.datetime],
    before_date: Optional[dt.datetime]
) -> bool:
    if not timestamp:
        return True

    post_dt = dt.datetime.fromtimestamp(timestamp, tz=dt.timezone.utc)

    if after_date and post_dt < after_date:
        return False

    if before_date and post_dt > before_date:
        return False

    return True


def build_user_agent(user_agent: Optional[str]) -> str:
    user_agent = user_agent or DEFAULT_USER_AGENT

    return user_agent


def detect_pain_points(title: str, body: str) -> str:
    combined = f"{title} {body}".lower()
    matches = []

    for category, keywords in PAIN_KEYWORDS.items():
        for keyword in keywords:
            if keyword in combined:
                matches.append(category)
                break

    return ", ".join(sorted(set(matches)))


def dedupe_posts(posts: Iterable[RedditPost]) -> List[RedditPost]:
    seen = set()
    unique = []

    for post in posts:
        key = post.permalink or post.id
        if key in seen:
            continue
        seen.add(key)
        unique.append(post)

    return unique


def post_unique_key(post: RedditPost) -> str:
    return post.id or post.reddit_url or post.post_url or post.permalink


def load_processed_posts(filename: str = PROCESSED_POSTS_FILE) -> set:
    if not os.path.exists(filename):
        return set()

    try:
        with open(filename, "r", encoding="utf-8") as file:
            data = json.load(file)

        if isinstance(data, list):
            return set(str(item) for item in data)

        if isinstance(data, dict):
            posts = data.get("processed_posts", [])
            return set(str(item) for item in posts)

        print(f"[Warning] {filename} has an unknown format. Starting with no processed posts.")
        return set()

    except (OSError, json.JSONDecodeError) as exc:
        print(f"[Warning] Could not read {filename}: {exc}. Starting with no processed posts.")
        return set()


def save_processed_posts(processed_posts: set, filename: str = PROCESSED_POSTS_FILE) -> None:
    with open(filename, "w", encoding="utf-8") as file:
        json.dump(sorted(processed_posts), file, indent=2)
        file.write("\n")


def slack_author(author: str) -> str:
    if not author or author == "[deleted]":
        return "unknown"
    return f"u/{author}"


def build_slack_message(
    posts: List[RedditPost],
    keyword: str,
    total_count: int,
    batch_number: int,
    total_batches: int
) -> str:
    lines = [
        f"New Reddit posts found for keyword '{keyword}'",
        f"Batch {batch_number}/{total_batches} | Posts in this batch: {len(posts)} | Total new: {total_count}",
        "",
    ]

    for index, post in enumerate(posts, start=1):
        link = post.reddit_url or post.post_url
        lines.extend(
            [
                f"{index}. {post.title}",
                f"   Subreddit: r/{post.subreddit or 'unknown'}",
                f"   Author: {slack_author(post.author)}",
                f"   Link: {link}",
                "",
            ]
        )

    return "\n".join(lines).strip()


def send_slack_notifications(posts: List[RedditPost], keyword: str, batch_size: int = 10) -> bool:
    webhook_url = os.getenv("SLACK_WEBHOOK_URL")

    if not posts:
        print("[Slack] No new posts to send.")
        return False

    if not webhook_url:
        print("[Slack] SLACK_WEBHOOK_URL is not set. Skipping Slack notification.")
        return False

    total_batches = (len(posts) + batch_size - 1) // batch_size

    for batch_number, start in enumerate(range(0, len(posts), batch_size), start=1):
        batch = posts[start:start + batch_size]
        message = build_slack_message(batch, keyword, len(posts), batch_number, total_batches)

        response = requests.post(
            webhook_url,
            json={"text": message},
            timeout=20
        )
        response.raise_for_status()
        print(f"[Slack] Sent batch {batch_number}/{total_batches} successfully.")

    return True


# ----------------------------
# Reddit Client
# ----------------------------

class RedditClient:
    def __init__(
        self,
        user_agent: str,
        timeout: int = 20,
        max_retries: int = 4,
        base_sleep: float = 1.5,
        polite_delay: float = 1.0
    ):
        self.session = requests.Session()
        self.session.headers.update(BROWSER_HEADERS)
        self.session.headers.update({"User-Agent": user_agent})
        self.timeout = timeout
        self.max_retries = max_retries
        self.base_sleep = base_sleep
        self.polite_delay = polite_delay

    def get_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        last_error = None

        for attempt in range(1, self.max_retries + 1):
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)

                if response.status_code == 429:
                    retry_after = response.headers.get("Retry-After")
                    sleep_for = float(retry_after) if retry_after else self.base_sleep * attempt * 2
                    print(f"[Rate limited] Sleeping for {sleep_for:.1f}s...")
                    time.sleep(sleep_for)
                    continue

                if response.status_code == 403:
                    last_error = RuntimeError("Reddit returned 403 Forbidden")
                    if attempt < self.max_retries:
                        sleep_for = self.base_sleep * attempt * 3
                        print(f"[Forbidden 403] Retrying in {sleep_for:.1f}s with browser headers...")
                        time.sleep(sleep_for)
                        continue

                    raise RuntimeError(
                        "Reddit returned 403 Forbidden after retries. GitHub-hosted runners can still be "
                        "blocked by Reddit even with browser-like headers. If this keeps happening, the next "
                        "production-safe step is a different runner/network or Reddit API access."
                    )

                if 500 <= response.status_code < 600:
                    sleep_for = self.base_sleep * attempt
                    print(f"[Server error {response.status_code}] Retrying in {sleep_for:.1f}s...")
                    time.sleep(sleep_for)
                    continue

                response.raise_for_status()

                if self.polite_delay:
                    time.sleep(self.polite_delay)

                return response.json()

            except requests.RequestException as exc:
                last_error = exc
                sleep_for = self.base_sleep * attempt
                print(f"[Request error] {exc}. Retrying in {sleep_for:.1f}s...")
                time.sleep(sleep_for)

            except json.JSONDecodeError as exc:
                raise RuntimeError(f"Could not decode Reddit response as JSON: {exc}") from exc

        raise RuntimeError(f"Request failed after {self.max_retries} attempts: {last_error}")

    def search_posts(
        self,
        query: str,
        subreddit: Optional[str] = None,
        sort: str = "relevance",
        time_filter: str = "week",
        limit: int = 100,
        after_date: Optional[dt.datetime] = None,
        before_date: Optional[dt.datetime] = None
    ) -> List[RedditPost]:
        if sort not in VALID_SORTS:
            raise ValueError(f"Invalid sort: {sort}. Valid values: {sorted(VALID_SORTS)}")

        if time_filter not in VALID_TIME_FILTERS:
            raise ValueError(f"Invalid time filter: {time_filter}. Valid values: {sorted(VALID_TIME_FILTERS)}")

        if subreddit:
            url = f"https://www.reddit.com/r/{subreddit}/search.json"
            restrict_sr = "1"
        else:
            url = "https://www.reddit.com/search.json"
            restrict_sr = None

        results: List[RedditPost] = []
        after_token = None
        count = 0

        progress_total = limit
        progress = tqdm(total=progress_total, desc=f"Searching: {query}", unit="post") if tqdm else None

        while len(results) < limit:
            batch_limit = min(100, limit - len(results))

            params = {
                "q": query,
                "sort": sort,
                "t": time_filter,
                "limit": batch_limit,
                "type": "link",
                "raw_json": 1,
            }

            if restrict_sr:
                params["restrict_sr"] = restrict_sr

            if after_token:
                params["after"] = after_token
                params["count"] = count

            data = self.get_json(url, params=params)
            listing = data.get("data", {})
            children = listing.get("children", [])

            if not children:
                break

            new_posts = []

            for child in children:
                post_data = child.get("data", {})
                created_ts = float(post_data.get("created_utc") or 0)

                if not timestamp_in_range(created_ts, after_date, before_date):
                    continue

                post = self._parse_post(post_data, query)
                new_posts.append(post)

            results.extend(new_posts)

            if progress:
                progress.update(len(new_posts))

            after_token = listing.get("after")
            count += len(children)

            if not after_token:
                break

        if progress:
            progress.close()

        return results[:limit]

    def fetch_top_comments(
        self,
        permalink: str,
        limit: int = 3,
        sort: str = "top"
    ) -> List[str]:
        if not permalink:
            return []

        url = f"https://www.reddit.com{permalink}.json"

        params = {
            "sort": sort,
            "limit": limit,
            "raw_json": 1
        }

        data = self.get_json(url, params=params)

        if not isinstance(data, list) or len(data) < 2:
            return []

        comments_listing = data[1].get("data", {}).get("children", [])
        comments = []

        for child in comments_listing:
            if child.get("kind") != "t1":
                continue

            comment_data = child.get("data", {})
            body = normalize_space(comment_data.get("body", ""))

            if not body or body in {"[deleted]", "[removed]"}:
                continue

            score = comment_data.get("score", 0)
            author = comment_data.get("author", "[deleted]")
            comments.append(f"{author} ({score}): {truncate(body, 350)}")

            if len(comments) >= limit:
                break

        return comments

    def _parse_post(self, post_data: Dict[str, Any], query: str) -> RedditPost:
        title = normalize_space(post_data.get("title", ""))
        selftext = normalize_space(post_data.get("selftext", ""))

        permalink = post_data.get("permalink", "")
        reddit_url = "https://www.reddit.com" + permalink if permalink else ""

        post_url = post_data.get("url_overridden_by_dest") or post_data.get("url") or reddit_url

        created_ts = float(post_data.get("created_utc") or 0)

        return RedditPost(
            id=post_data.get("id", ""),
            title=title,
            subreddit=post_data.get("subreddit", ""),
            author=post_data.get("author", "[deleted]"),
            score=safe_int(post_data.get("score", 0)),
            upvote_ratio=post_data.get("upvote_ratio"),
            num_comments=safe_int(post_data.get("num_comments", 0)),
            created_utc=utc_from_timestamp(created_ts),
            created_timestamp=created_ts,
            post_url=post_url,
            reddit_url=reddit_url,
            selftext=selftext,
            selftext_preview=truncate(selftext, 500),
            flair=post_data.get("link_flair_text") or "",
            domain=post_data.get("domain") or "",
            is_self=bool(post_data.get("is_self", False)),
            is_video=bool(post_data.get("is_video", False)),
            over_18=bool(post_data.get("over_18", False)),
            spoiler=bool(post_data.get("spoiler", False)),
            locked=bool(post_data.get("locked", False)),
            stickied=bool(post_data.get("stickied", False)),
            permalink=permalink,
            query=query,
            matched_pain_points=detect_pain_points(title, selftext)
        )


# ----------------------------
# Filtering
# ----------------------------

def apply_filters(
    posts: List[RedditPost],
    min_score: int = 0,
    min_comments: int = 0,
    exclude_nsfw: bool = False,
    exclude_locked: bool = False,
    exclude_stickied: bool = False,
    require_selftext: bool = False,
    keyword_filter: Optional[str] = None
) -> List[RedditPost]:
    filtered = []

    keyword_filter_lower = keyword_filter.lower() if keyword_filter else None

    for post in posts:
        if post.score < min_score:
            continue

        if post.num_comments < min_comments:
            continue

        if exclude_nsfw and post.over_18:
            continue

        if exclude_locked and post.locked:
            continue

        if exclude_stickied and post.stickied:
            continue

        if require_selftext and not post.selftext:
            continue

        if keyword_filter_lower:
            haystack = f"{post.title} {post.selftext}".lower()
            if keyword_filter_lower not in haystack:
                continue

        filtered.append(post)

    return filtered


# ----------------------------
# Export
# ----------------------------

def save_csv(posts: List[RedditPost], filename: str) -> None:
    fieldnames = [
        "query",
        "title",
        "subreddit",
        "author",
        "score",
        "upvote_ratio",
        "num_comments",
        "created_utc",
        "reddit_url",
        "post_url",
        "selftext_preview",
        "flair",
        "domain",
        "is_self",
        "is_video",
        "over_18",
        "spoiler",
        "locked",
        "stickied",
        "matched_pain_points",
        "top_comments"
    ]

    with open(filename, mode="w", newline="", encoding="utf-8") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=fieldnames)
        writer.writeheader()

        for post in posts:
            row = asdict(post)
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def save_json(posts: List[RedditPost], filename: str) -> None:
    with open(filename, mode="w", encoding="utf-8") as jsonfile:
        json.dump([asdict(post) for post in posts], jsonfile, indent=2, ensure_ascii=False)


# ----------------------------
# Analysis
# ----------------------------

def print_summary(posts: List[RedditPost]) -> None:
    print("\n" + "=" * 70)
    print("REDDIT RESEARCH SUMMARY")
    print("=" * 70)

    if not posts:
        print("No posts found after filters.")
        return

    total_posts = len(posts)
    total_comments = sum(post.num_comments for post in posts)
    avg_score = sum(post.score for post in posts) / total_posts
    avg_comments = total_comments / total_posts

    top_by_score = max(posts, key=lambda p: p.score)
    top_by_comments = max(posts, key=lambda p: p.num_comments)

    subreddits = Counter(post.subreddit for post in posts if post.subreddit)
    authors = Counter(post.author for post in posts if post.author and post.author != "[deleted]")

    pain_counter = Counter()
    for post in posts:
        if post.matched_pain_points:
            for tag in post.matched_pain_points.split(", "):
                pain_counter[tag] += 1

    print(f"Total posts: {total_posts}")
    print(f"Total comments: {total_comments}")
    print(f"Average score: {avg_score:.2f}")
    print(f"Average comments: {avg_comments:.2f}")

    print("\nTop post by score:")
    print(f"- {top_by_score.title}")
    print(f"  Score: {top_by_score.score}, Comments: {top_by_score.num_comments}")
    print(f"  URL: {top_by_score.reddit_url}")

    print("\nTop post by comments:")
    print(f"- {top_by_comments.title}")
    print(f"  Score: {top_by_comments.score}, Comments: {top_by_comments.num_comments}")
    print(f"  URL: {top_by_comments.reddit_url}")

    print("\nTop subreddits:")
    for subreddit, count in subreddits.most_common(10):
        print(f"- r/{subreddit}: {count}")

    print("\nDetected pain points:")
    if pain_counter:
        for pain, count in pain_counter.most_common():
            print(f"- {pain}: {count}")
    else:
        print("- No clear pain-point tags detected.")

    print("\nMost active authors:")
    for author, count in authors.most_common(10):
        print(f"- u/{author}: {count}")

    print("=" * 70)


def print_top_posts(posts: List[RedditPost], limit: int = 10) -> None:
    print("\nTOP POSTS")
    print("-" * 70)

    sorted_posts = sorted(
        posts,
        key=lambda p: (p.num_comments, p.score),
        reverse=True
    )

    for idx, post in enumerate(sorted_posts[:limit], start=1):
        print(f"\n{idx}. {post.title}")
        print(f"   r/{post.subreddit} | Score: {post.score} | Comments: {post.num_comments}")
        print(f"   Pain points: {post.matched_pain_points or 'None'}")
        print(f"   {post.reddit_url}")


# ----------------------------
# Automated Defaults
# ----------------------------

def automated_args() -> argparse.Namespace:
    return argparse.Namespace(
        query=AUTOMATED_KEYWORD,
        queries_file=None,
        subreddit=None,
        sort="new",
        time="day",
        limit=100,
        output="reddit_vimeo",
        formats=["json"],
        user_agent=None,
        timeout=20,
        max_retries=4,
        delay=1.0,
        min_score=0,
        min_comments=0,
        exclude_nsfw=False,
        exclude_locked=False,
        exclude_stickied=False,
        require_selftext=False,
        keyword_filter=None,
        after_date=None,
        before_date=None,
        include_comments=False,
        top_comments_limit=3,
        comments_sort="top",
        top_print=10,
        processed_file=PROCESSED_POSTS_FILE,
        skip_slack=False
    )


# ----------------------------
# CLI
# ----------------------------

def load_queries(args: argparse.Namespace) -> List[str]:
    queries = []

    if args.query:
        queries.append(args.query)

    if args.queries_file:
        with open(args.queries_file, "r", encoding="utf-8") as file:
            for line in file:
                clean = line.strip()
                if clean and not clean.startswith("#"):
                    queries.append(clean)

    queries = list(dict.fromkeys(queries))

    if not queries:
        raise ValueError("Please provide --query or --queries-file")

    return queries


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Search Reddit for posts and export research data."
    )

    parser.add_argument("--query", help="Search query, for example: 'vimeo alternative'")
    parser.add_argument("--queries-file", help="Text file with one query per line")

    parser.add_argument("--subreddit", help="Subreddit name without r/, for example: vimeo")
    parser.add_argument(
        "--sort",
        default="relevance",
        choices=sorted(VALID_SORTS),
        help="Reddit search sort"
    )
    parser.add_argument(
        "--time",
        default="week",
        choices=sorted(VALID_TIME_FILTERS),
        help="Reddit time filter"
    )

    parser.add_argument("--limit", type=int, default=100, help="Total results to fetch")
    parser.add_argument("--output", default="reddit_research", help="Output filename prefix")
    parser.add_argument(
        "--formats",
        nargs="+",
        default=["csv"],
        choices=["csv", "json"],
        help="Export formats"
    )

    parser.add_argument("--user-agent", help="Custom Reddit User-Agent")
    parser.add_argument("--timeout", type=int, default=20, help="Request timeout in seconds")
    parser.add_argument("--max-retries", type=int, default=4, help="Max retries per request")
    parser.add_argument("--delay", type=float, default=1.0, help="Delay between requests")

    parser.add_argument("--min-score", type=int, default=0, help="Minimum Reddit score")
    parser.add_argument("--min-comments", type=int, default=0, help="Minimum number of comments")
    parser.add_argument("--exclude-nsfw", action="store_true", help="Exclude NSFW posts")
    parser.add_argument("--exclude-locked", action="store_true", help="Exclude locked posts")
    parser.add_argument("--exclude-stickied", action="store_true", help="Exclude stickied posts")
    parser.add_argument("--require-selftext", action="store_true", help="Only include text posts with body content")
    parser.add_argument("--keyword-filter", help="Only keep posts containing this keyword in title/body")

    parser.add_argument("--after-date", type=parse_date, help="Only posts after YYYY-MM-DD")
    parser.add_argument("--before-date", type=parse_date, help="Only posts before YYYY-MM-DD")

    parser.add_argument("--include-comments", action="store_true", help="Fetch top comments for each post")
    parser.add_argument("--top-comments-limit", type=int, default=3, help="Top comments per post")
    parser.add_argument(
        "--comments-sort",
        default="top",
        choices=["top", "new", "controversial", "old", "qa"],
        help="Comment sorting"
    )

    parser.add_argument("--top-print", type=int, default=10, help="Number of top posts to print")
    parser.add_argument(
        "--processed-file",
        default=PROCESSED_POSTS_FILE,
        help="File used to remember posts that were already sent to Slack"
    )
    parser.add_argument("--skip-slack", action="store_true", help="Do not send Slack notifications")

    if len(sys.argv) == 1:
        return automated_args()

    return parser.parse_args()


# ----------------------------
# Main
# ----------------------------

def main() -> None:
    args = parse_args()
    print("[Start] Reddit monitor started.")
    print(f"[Config] Query: {args.query or args.queries_file}")
    print(f"[Config] Sort: {args.sort} | Time: {args.time} | Limit: {args.limit}")

    user_agent = build_user_agent(args.user_agent)

    client = RedditClient(
        user_agent=user_agent,
        timeout=args.timeout,
        max_retries=args.max_retries,
        polite_delay=args.delay
    )

    queries = load_queries(args)
    all_posts: List[RedditPost] = []

    for query in queries:
        print(f"\nSearching Reddit for: {query}")
        if args.subreddit:
            print(f"Scope: r/{args.subreddit}")
        else:
            print("Scope: all Reddit")

        posts = client.search_posts(
            query=query,
            subreddit=args.subreddit,
            sort=args.sort,
            time_filter=args.time,
            limit=args.limit,
            after_date=args.after_date,
            before_date=args.before_date
        )

        all_posts.extend(posts)

    all_posts = dedupe_posts(all_posts)

    all_posts = apply_filters(
        all_posts,
        min_score=args.min_score,
        min_comments=args.min_comments,
        exclude_nsfw=args.exclude_nsfw,
        exclude_locked=args.exclude_locked,
        exclude_stickied=args.exclude_stickied,
        require_selftext=args.require_selftext,
        keyword_filter=args.keyword_filter
    )
    print(f"[Results] {len(all_posts)} results found after filters.")

    processed_posts = load_processed_posts(args.processed_file)
    new_posts = []

    for post in all_posts:
        key = post_unique_key(post)
        if key and key in processed_posts:
            continue
        new_posts.append(post)

    duplicates_skipped = len(all_posts) - len(new_posts)
    print(f"[Duplicates] {duplicates_skipped} already processed posts skipped.")
    print(f"[New] {len(new_posts)} new posts ready for Slack.")

    if args.include_comments and all_posts:
        print("\nFetching top comments...")
        iterator = tqdm(all_posts, desc="Comments", unit="post") if tqdm else all_posts

        for post in iterator:
            comments = client.fetch_top_comments(
                permalink=post.permalink,
                limit=args.top_comments_limit,
                sort=args.comments_sort
            )
            post.top_comments = " || ".join(comments)

    timestamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    base_filename = f"{args.output}_{timestamp}"

    if "csv" in args.formats:
        csv_filename = f"{base_filename}.csv"
        save_csv(all_posts, csv_filename)
        print(f"\nSaved CSV: {csv_filename}")

    if "json" in args.formats:
        json_filename = f"{base_filename}.json"
        save_json(all_posts, json_filename)
        print(f"Saved JSON: {json_filename}")

    print_summary(all_posts)
    print_top_posts(all_posts, limit=args.top_print)

    if args.skip_slack:
        print("[Slack] Skipped because --skip-slack was used.")
    elif not all_posts:
        print("[Slack] No Reddit results found. Slack notification not sent.")
    elif not new_posts:
        print("[Slack] All results were duplicates. Slack notification not sent.")
    else:
        keyword_label = args.query or "configured queries"
        slack_sent = send_slack_notifications(new_posts, keyword_label)

        if slack_sent:
            for post in new_posts:
                key = post_unique_key(post)
                if key:
                    processed_posts.add(key)

            save_processed_posts(processed_posts, args.processed_file)
            print(f"[Duplicates] Saved {len(processed_posts)} processed posts to {args.processed_file}.")
        else:
            print("[Duplicates] Processed posts were not updated because Slack was not sent.")

    print("\nDone.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"\n[Error] {exc}")
        sys.exit(1)
