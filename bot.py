import os
import json
import time
import feedparser
from pydantic import BaseModel
from google import genai
from google.genai import types
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from atproto import Client, Request, models

# --- CONFIGURATION ---
RSS_URL = "https://news.google.com/rss/headlines/section/topic/ENTERTAINMENT?hl=en-US&gl=US&ceid=US:en"
HISTORY_FILE = "posted.txt"

GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
BLOG_ID = os.environ["BLOGGER_BLOG_ID"]
CLIENT_ID = os.environ["GOOGLE_CLIENT_ID"]
CLIENT_SECRET = os.environ["GOOGLE_CLIENT_SECRET"]
REFRESH_TOKEN = os.environ["GOOGLE_REFRESH_TOKEN"]
BSKY_HANDLE = os.environ["BSKY_HANDLE"]
BSKY_PASSWORD = os.environ["BSKY_PASSWORD"]

class ArticleOutput(BaseModel):
    blog_title: str
    blog_html: str
    tags: list[str]
    bluesky_post: str
    card_description: str

def get_posted_links():
    if not os.path.exists(HISTORY_FILE):
        return set()
    with open(HISTORY_FILE, "r", encoding="utf-8") as f:
        return set(line.strip() for line in f if line.strip())

def save_posted_link(link):
    with open(HISTORY_FILE, "a", encoding="utf-8") as f:
        f.write(link + "\n")

def fetch_latest_news(posted_links):
    feed = feedparser.parse(RSS_URL)
    for entry in feed.entries:
        if entry.link not in posted_links:
            return {
                "title": entry.title,
                "link": entry.link,
                "summary": entry.get("summary", entry.title)
            }
    return None

def generate_content(news_item):
    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = f"""
    You are an engaging entertainment and celebrity news writer. 
    Rewrite the following trending news item into an original, catchy, 350-word blog post.
    
    Source Headline: {news_item['title']}
    Source Snippet: {news_item['summary']}
    
    Requirements:
    - blog_title: Catchy, click-worthy headline (no clickbait lies).
    - blog_html: Clean HTML using <h2>, <p>, and <ul>/<li> tags. Do NOT include <h1> or <html>/<body> wrappers. Add a "Why Fans Are Talking" section with commentary.
    - tags: 3 to 5 relevant celebrity/entertainment tags.
    - bluesky_post: A punchy, engaging social media teaser under 220 characters with 2 hashtags (do NOT include the URL in this text, it will be attached as a link card).
    - card_description: A 1-sentence preview summary under 120 characters.
    """

    models_to_try = ["gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]

    for model_name in models_to_try:
        try:
            print(f"Trying model: {model_name}...")
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ArticleOutput,
                    temperature=0.7,
                ),
            )
            return json.loads(response.text)
        except Exception as e:
            print(f"Model {model_name} failed ({e}). Switching to backup...")
            time.sleep(3)

    raise RuntimeError("All Gemini models are temporarily busy. Will retry on next scheduled run.")

def publish_to_blogger(article):
    creds = Credentials(
        token=None,
        refresh_token=REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        scopes=["https://www.googleapis.com/auth/blogger"]
    )
    service = build("blogger", "v3", credentials=creds)

    body = {
        "kind": "blogger#post",
        "blog": {"id": BLOG_ID},
        "title": article["blog_title"],
        "content": article["blog_html"],
        "labels": article["tags"]
    }

    post = service.posts().insert(blogId=BLOG_ID, body=body, isDraft=False).execute()
    return post["url"]

def post_to_bluesky(article, blog_url):
    # Increase timeout from 5s default to 30s and retry up to 3 times
    for attempt in range(1, 4):
        try:
            print(f"Posting to Bluesky (attempt {attempt}/3)...")
            custom_request = Request(timeout=30.0)
            client = Client(request=custom_request)
            client.login(BSKY_HANDLE, BSKY_PASSWORD)

            embed_external = models.AppBskyEmbedExternal.Main(
                external=models.AppBskyEmbedExternal.External(
                    title=article["blog_title"],
                    description=article["card_description"],
                    uri=blog_url,
                )
            )

            client.send_post(
                text=article["bluesky_post"],
                embed=embed_external
            )
            return
        except Exception as e:
            print(f"Bluesky attempt {attempt} failed: {e}")
            if attempt < 3:
                time.sleep(5)
            else:
                print("Warning: Bluesky timed out after 3 attempts, skipping social post so Blogger history still saves.")

def main():
    posted_links = get_posted_links()
    news_item = fetch_latest_news(posted_links)

    if not news_item:
        print("No new stories found.")
        return

    print(f"Processing: {news_item['title']}")
    article = generate_content(news_item)

    live_url = publish_to_blogger(article)
    print(f"Published to Blogger: {live_url}")

    # Save link immediately after Blogger succeeds so it never double-posts to Blogger
    save_posted_link(news_item["link"])

    post_to_bluesky(article, live_url)
    print("Done!")

if __name__ == "__main__":
    main()
