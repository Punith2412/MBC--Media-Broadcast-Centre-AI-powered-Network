# MBC — Media Broadcast Centre

![MBC Banner](./assets/mbc-banner.svg)

**Live App:** [https://mbc-media-broadcast-centre-ai-powered.onrender.com/](https://mbc-media-broadcast-centre-ai-powered.onrender.com/)

**AI-powered full-stack CMS for articles, videos, and podcasts.**

---

## App Preview

![MBC App Preview](./assets/mbc-preview.svg)

---

## Features

| Module | Description |
|--------|-------------|
| **Content Management** | Create, edit, and publish articles, videos, and podcasts |
| **AI Assistant** | Integrated Groq LLaMA-3 for content curation and generation (`/ai-assistant`) |
| **Category & Search** | Multi-category newsroom feeds and full-text article search |
| **Admin Panel & Auth** | Secure authentication (`/login`, `/register`) with role-based access |
| **Dark UI** | Custom dark-themed responsive broadcast interface |
| **Database** | SQLite with SQLAlchemy ORM |

## Tech Stack

- **Backend:** Python, Flask, SQLAlchemy
- **Frontend:** HTML, CSS, JavaScript
- **AI:** Groq API (LLaMA-3)
- **Database:** SQLite
- **Deployment:** Render ([mbc-media-broadcast-centre-ai-powered.onrender.com](https://mbc-media-broadcast-centre-ai-powered.onrender.com/))

## Setup

```bash
git clone https://github.com/Punith2412/MBC--Media-Broadcast-Centre-AI-powered-Network.git
cd MBC--Media-Broadcast-Centre-AI-powered-Network
pip install -r requirements.txt
python app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000) or visit the live site at [https://mbc-media-broadcast-centre-ai-powered.onrender.com/](https://mbc-media-broadcast-centre-ai-powered.onrender.com/).
