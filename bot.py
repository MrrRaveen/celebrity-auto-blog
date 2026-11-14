import os
import json
import time
import requests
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
UNSPLASH_API_KEY = os.environ["UNSPLASH_API_KEY"]

class ArticleOutput(BaseModel):
    blog_title: str
    blog_html: str
    tags: list[str]
    bluesky_post: str
    card_description: str
    image_search_keyword: str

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

def fetch_free_image(keyword):
    """Searches Unsplash for a free royalty-free photo"""
    url = f"https://api.unsplash.com/search/photos?query={keyword}&client_id={UNSPLASH_API_KEY}&per_page=1"
    
    try:
        response = requests.get(url)
        data = response.json()
        if data.get("results"):
            photo_url = data["results"][0]["urls"]["regular"]
            img_bytes = requests.get(photo_url).content
            return photo_url, img_bytes
    except Exception as e:
        print(f"Image fetch failed: {e}")
    
    # Fallback default generic entertainment image
    fallback_url = "https://images.unsplash.com/photo-1514525253161-7a46d19cd819?w=1080"
    return fallback_url, requests.get(fallback_url).content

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
    - image_search_keyword: 2 or 3 simple English words to find a relevant stock photo on Unsplash (e.g., "red carpet event", "concert stage", "celebrity").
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

    raise RuntimeError("All Gemini models are temporarily busy.")

def publish_to_blogger(article, image_url):
    creds = Credentials(
        token=None,
        refresh_token=REFRESH_TOKEN,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=CLIENT_ID,
        client_secret=CLIENT_SECRET,
        scopes=["https://www.googleapis.com/auth/blogger"]
    )
    service = build("blogger", "v3", credentials=creds)

    image_html = f'<div style="text-align: center; margin-bottom: 20px;"><img src="{image_url}" alt="{article["blog_title"]}" style="max-width: 100%; height: auto; border-radius: 8px;" /></div>'
    full_content = image_html + article["blog_html"]

    body = {
        "kind": "blogger#post",
        "blog": {"id": BLOG_ID},
        "title": article["blog_title"],
        "content": full_content,
        "labels": article["tags"]
    }

    post = service.posts().insert(blogId=BLOG_ID, body=body, isDraft=False).execute()
    return post["url"]

def post_to_bluesky(article, blog_url, image_bytes):
    for attempt in range(1, 4):
        try:
            print(f"Posting to Bluesky with image (attempt {attempt}/3)...")
            custom_request = Request(timeout=30.0)
            client = Client(request=custom_request)
            client.login(BSKY_HANDLE, BSKY_PASSWORD)

            upload_resp = client.upload_blob(image_bytes)
            thumb_blob = upload_resp.blob

            embed_external = models.AppBskyEmbedExternal.Main(
                external=models.AppBskyEmbedExternal.External(
                    title=article["blog_title"],
                    description=article["card_description"],
                    uri=blog_url,
                    thumb=thumb_blob,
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
                print("Skipping Bluesky social post after 3 timeouts.")

def main():
    posted_links = get_posted_links()
    news_item = fetch_latest_news(posted_links)

    if not news_item:
        print("No new stories found.")
        return

    print(f"Processing: {news_item['title']}")
    article = generate_content(news_item)

    print(f"Fetching free image for keyword: {article['image_search_keyword']}")
    image_url, image_bytes = fetch_free_image(article['image_search_keyword'])

    live_url = publish_to_blogger(article, image_url)
    print(f"Published to Blogger with Image: {live_url}")

    save_posted_link(news_item["link"])

    post_to_bluesky(article, live_url, image_bytes)
    print("Done!")

if __name__ == "__main__":
    main()
