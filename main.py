import os
import requests
from datetime import datetime, timedelta
import json

SORSA_KEY = os.environ["SORSA_API_KEY"]
DEEPSEEK_KEY = os.environ["DEEPSEEK_API_KEY"]
WEBHOOK = os.environ["DISCORD_WEBHOOK"]

def search_tweets():
    query = '(AI OR "artificial intelligence" OR LLM OR Claude OR GPT OR Grok OR "machine learning") min_faves:500 -is:retweet lang:en'
    resp = requests.post(
        "https://api.sorsa.io/v3/search-tweets",
        headers={"ApiKey": SORSA_KEY, "Content-Type": "application/json"},
        json={"query": query, "order": "popular"}
    )
    data = resp.json()
    return data.get("tweets", [])[:8]

def summarize(text):
    resp = requests.post(
        "https://api.deepseek.com/chat/completions",
        headers={
            "Authorization": f"Bearer {DEEPSEEK_KEY}",
            "Content-Type": "application/json"
        },
        json={
            "model": "deepseek-v4-flash",
            "messages": [
                {"role": "system", "content": "你是一个简洁的中文摘要助手。用1-2句话总结推文核心内容，保持客观中立。"},
                {"role": "user", "content": text[:1500]}
            ],
            "max_tokens": 100
        }
    )
    return resp.json()["choices"][0]["message"]["content"].strip()

def get_image(tweet):
    entities = tweet.get("entities") or []
    for e in entities:
        if e.get("type") in ["photo", "video", "animated_gif"]:
            return e.get("preview") or e.get("link")
    return None

def send_to_discord(tweets):
    embeds = []
    for i, t in enumerate(tweets, 1):
        user = t.get("user", {})
        summary = summarize(t.get("full_text", ""))
        image_url = get_image(t)
        embed = {
            "title": f"{i}. @{user.get('username', 'unknown')}",
            "description": f"{summary}\n\n❤️ {t.get('likes_count', 0)} | 🔁 {t.get('retweet_count', 0)} | 👀 {t.get('view_count', 0)}",
            "url": f"https://x.com/{user.get('username')}/status/{t.get('id')}",
            "color": 0x1DA1F2
        }
        if image_url:
            embed["thumbnail"] = {"url": image_url}
        embeds.append(embed)

    # Discord 一次最多10个embed，我们分批发
    for i in range(0, len(embeds), 8):
        chunk = embeds[i:i+8]
        payload = {
            "content": f"**今日 AI 高推文**（{datetime.utcnow().strftime('%Y-%m-%d')}）",
            "embeds": chunk
        }
        requests.post(WEBHOOK, json=payload)

if __name__ == "__main__":
    tweets = search_tweets()
    if tweets:
        send_to_discord(tweets)
        print(f"Sent {len(tweets)} tweets")
    else:
        print("No tweets found")
