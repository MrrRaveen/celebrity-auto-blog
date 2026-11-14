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
    celebrity_name: str
    fallback_keyword: str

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

def fetch_real_celebrity_image(celebrity_name, fallback_keyword):
    """1. Tries Wikimedia Commons for a real photo of the celebrity. 2. Falls back to landscape Unsplash."""
    headers = {"User-Agent": "CelebrityNewsBot/1.0 (https://denniss-celebrity-news.blogspot.com)"}
    
    # Step 1: Search Wikimedia Commons for the actual celebrity/person
    if celebrity_name and celebrity_name.lower() != "none":
        try:
            wiki_url = "https://commons.wikimedia.org/w/api.php"
            params = {
                "action": "query",
                "generator": "search",
                "gsrsearch": f"filetype:bitmap {celebrity_name}",
                "gsrnamespace": 6,  # File namespace
                "gsrlimit": 5,
                "prop": "imageinfo",
                "iiprop": "url|size",
                "iiurlwidth": 1000,
                "format": "json"
            }
            resp = requests.get(wiki_url, params=params, headers=headers, timeout=10).json()
            pages = resp.get("query", {}).get("pages", {})
            
            for page_id in pages:
                info = pages[page_id].get("imageinfo", [{}])[0]
                thumb_url = info.get("thumburl") or info.get("url")
                # Ensure it's a valid photo format (skip PDFs, SVGs, or tiny icons)
                if thumb_url and any(thumb_url.lower().endswith(ext) for ext in [".jpg", ".jpeg", ".png"]):
                    img_resp = requests.get(thumb_url, headers=headers, timeout=10)
                    if img_resp.status_code == 200 and len(img_resp.content) < 950000:
                        print(f"Found real Wikimedia photo for {celebrity_name}!")
                        return thumb_url, img_resp.content
        except Exception as e:
            print(f"Wikimedia search failed: {e}")

    # Step 2: Fallback to landscape Unsplash photo
    print(f"Using landscape Unsplash fallback for: {fallback_keyword}")
    unsplash_url = f"https://api.unsplash.com/search/photos?query={fallback_keyword}&orientation=landscape&client_id={UNSPLASH_API_KEY}&per_page=1"
    try:
        data = requests.get(unsplash_url, timeout=10).json()
        if data.get("results"):
            photo_url = data["results"][0]["urls"]["regular"]
            img_bytes = requests.get(photo_url, timeout=10).content
            return photo_url, img_bytes
    except Exception as e:
        print(f"Unsplash fetch failed: {e}")

    # Step 3: Emergency default landscape image
    default_url = "https://images.unsplash.com/photo-1514525253161-7a46d19cd819?w=1080"
    return default_url, requests.get(default_url).content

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
    - celebrity_name: The full name of the main celebrity, actor, athlete, or musician in this story (e.g., "Sam Hartman" or "Taylor Swift"). If there is no specific person, return "None".
    - fallback_keyword: 2 simple English words for a landscape stock photo if the celebrity photo isn't found (e.g., "red carpet", "movie premiere", "football stadium").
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
            print(f"Posting to Bluesky with link card + image (attempt {attempt}/3)...")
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

    print(f"Searching real photo for: {article['celebrity_name']}")
    image_url, image_bytes = fetch_real_celebrity_image(article['celebrity_name'], article['fallback_keyword'])

    live_url = publish_to_blogger(article, image_url)
    print(f"Published to Blogger with Image: {live_url}")

    save_posted_link(news_item["link"])

    post_to_bluesky(article, live_url, image_bytes)
    print("Done!")

if __name__ == "__main__":
    main()
