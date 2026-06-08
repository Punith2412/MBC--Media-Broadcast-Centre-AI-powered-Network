import os
import re
import secrets
import smtplib
import requests
from datetime import datetime, timedelta
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from flask_bcrypt import Bcrypt
from flask_mail import Mail, Message
import threading
from flask import render_template_string
from dotenv import load_dotenv
from pathlib import Path
from sqlalchemy import or_

_base = Path(__file__).resolve().parent
_env_loaded = False
for _env_name in [".env", "_env"]:
    _env_path = _base / _env_name
    if _env_path.exists():
        load_dotenv(dotenv_path=str(_env_path), override=True)
        _env_loaded = True
        break
if not _env_loaded:
    load_dotenv()

from flask import Flask, render_template, request, redirect, url_for, flash, session, jsonify, abort, Response, stream_with_context
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.sql.expression import func
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from markupsafe import Markup
import markdown
import anthropic
from config import Config
from flask_wtf import FlaskForm
from wtforms import StringField, PasswordField
from wtforms.validators import DataRequired, Length, Email
from itsdangerous import URLSafeTimedSerializer
from werkzeug.utils import secure_filename
import ai_service

app = Flask(__name__)
app.config.from_object(Config)

if not app.config.get('SECRET_KEY') or app.config['SECRET_KEY'] == 'your-secret-key-here':
    _env_secret = os.environ.get('SECRET_KEY')
    if _env_secret:
        app.config['SECRET_KEY'] = _env_secret
    else:
        raise RuntimeError(
            "SECRET_KEY is not set. Add SECRET_KEY=<random-value> to your .env file."
        )

basedir = os.path.abspath(os.path.dirname(__file__))
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(basedir, 'mbc_network.db')
app.config.setdefault('SQLALCHEMY_TRACK_MODIFICATIONS', False)

MAIL_USERNAME = os.environ.get('MAIL_USERNAME', '').strip()
MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD', '').strip()
MAIL_FROM     = os.environ.get('MAIL_FROM', MAIL_USERNAME).strip()
SITE_URL      = os.environ.get('SITE_URL', 'http://127.0.0.1:5000').strip()

app.config['MAIL_SERVER']         = 'smtp.gmail.com'
app.config['MAIL_PORT']           = 587
app.config['MAIL_USE_TLS']        = True
app.config['MAIL_USERNAME']       = MAIL_USERNAME
app.config['MAIL_PASSWORD']       = MAIL_PASSWORD
app.config['MAIL_DEFAULT_SENDER'] = MAIL_FROM or MAIL_USERNAME

mail = Mail(app)

def send_email(subject, recipients, html_body):
    sender = MAIL_FROM or MAIL_USERNAME
    if not MAIL_USERNAME or not MAIL_PASSWORD:
        print("ERROR: MAIL_USERNAME or MAIL_PASSWORD not set in .env — email not sent.")
        return

    def _send():
        try:
            msg = MIMEMultipart('alternative')
            msg['Subject'] = subject
            msg['From']    = sender
            msg['To']      = ', '.join(recipients)
            msg.attach(MIMEText(html_body, 'html', 'utf-8'))

            with smtplib.SMTP('smtp.gmail.com', 587, timeout=20) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(MAIL_USERNAME, MAIL_PASSWORD)
                server.sendmail(sender, recipients, msg.as_bytes())
                print(f"[EMAIL OK] '{subject}' → {recipients}")
        except smtplib.SMTPAuthenticationError:
            print("ERROR: Gmail auth failed. Make sure you use an App Password, not your regular Gmail password.")
            print("Guide: https://myaccount.google.com/apppasswords")
        except Exception as e:
            print(f"ERROR sending email: {e}")

    threading.Thread(target=_send, daemon=True).start()

NEWSDATA_KEY = os.environ.get('NEWSDATA_KEY', '')
if not NEWSDATA_KEY:
    print("WARNING: NEWSDATA_KEY is not set in environment.")

app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {'connect_args': {'timeout': 15}}
db = SQLAlchemy(app)
app.config['UPLOAD_FOLDER'] = os.path.join(basedir, 'static', 'uploads', 'videos')
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

bcrypt = Bcrypt(app)
login_manager = LoginManager(app)
login_manager.login_view = 'public_login'
login_manager.login_message_category = 'error'

serializer = URLSafeTimedSerializer(app.config['SECRET_KEY'])

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))

class SignupForm(FlaskForm):
    username = StringField('Username', validators=[DataRequired(), Length(min=3)])
    email    = StringField('Email', validators=[DataRequired(), Email()])
    password = PasswordField('Password', validators=[DataRequired(), Length(min=8)])

class LoginForm(FlaskForm):
    username = StringField('Username', validators=[DataRequired()])
    password = PasswordField('Password', validators=[DataRequired()])

# ── Models ────────────────────────────────────────────────────
class User(db.Model, UserMixin):
    __tablename__ = 'users'
    id           = db.Column(db.Integer, primary_key=True)
    username     = db.Column(db.String(80), unique=True, nullable=False)
    email        = db.Column(db.String(200), unique=True, nullable=True)
    first_name   = db.Column(db.String(80), nullable=True)
    last_name    = db.Column(db.String(80), nullable=True)
    password     = db.Column(db.String(128), nullable=False)
    is_admin     = db.Column(db.Boolean, default=False)
    is_creator   = db.Column(db.Boolean, default=False)
    creator_type = db.Column(db.String(32), nullable=True)
    reset_token  = db.Column(db.String(200), nullable=True)
    reset_expiry = db.Column(db.DateTime, nullable=True)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)

    @property
    def display_name(self):
        if self.first_name:
            return f"{self.first_name} {self.last_name or ''}".strip()
        return self.username

    def set_password(self, raw_password):
        self.password = bcrypt.generate_password_hash(raw_password).decode('utf-8')

    def check_password(self, raw_password):
        return bcrypt.check_password_hash(self.password, raw_password)

VIDEO_CATEGORY_SLUGS = [
    'finance-investing', 'entrepreneurship', 'personal-development',
    'tech-ai', 'motivation', 'business-startups',
]
AUDIO_CATEGORY_SLUGS = [
    'news-politics', 'comedy', 'society-culture', 'true-crime', 'business',
    'health-science', 'technology', 'history', 'arts-entertainment', 'sports',
]

class Category(db.Model):
    __tablename__ = 'categories'
    id   = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    slug = db.Column(db.String(80), unique=True, nullable=False)

class Post(db.Model):
    __tablename__ = 'posts'
    id             = db.Column(db.Integer, primary_key=True)
    title          = db.Column(db.String(200), nullable=False)
    slug           = db.Column(db.String(200), unique=True, nullable=False)
    content        = db.Column(db.Text, nullable=False)
    excerpt        = db.Column(db.Text)
    category_id    = db.Column(db.Integer, db.ForeignKey('categories.id'))
    author_id      = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=True)
    author_name    = db.Column(db.String(80), default='Admin')
    featured_image = db.Column(db.String(500))
    is_breaking    = db.Column(db.Boolean, default=False)
    status         = db.Column(db.String(20), default='published')
    post_type      = db.Column(db.String(20), default='article')   # 'article' | 'video' | 'audio'
    views          = db.Column(db.Integer, default=0)
    created_at     = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at     = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    category       = db.relationship('Category', backref='posts')
    author         = db.relationship('User', backref='posts', foreign_keys=[author_id])

    @property
    def category_name(self):
        return self.category.name if self.category else 'General'

class Subscriber(db.Model):
    __tablename__ = 'subscribers'
    id         = db.Column(db.Integer, primary_key=True)
    email      = db.Column(db.Text, unique=True, nullable=False)
    status     = db.Column(db.Text, default='active')
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

with app.app_context():
    db.create_all()

    try:
        from sqlalchemy import text
        needs_fix = Post.query.filter(
            (Post.post_type == None) | (Post.post_type == '')
        ).all()
        if needs_fix:
            video_slugs = set(VIDEO_CATEGORY_SLUGS)
            audio_slugs = set(AUDIO_CATEGORY_SLUGS)
            for p in needs_fix:
                cat_slug = p.category.slug if p.category else ''
                if cat_slug in video_slugs:
                    p.post_type = 'video'
                elif cat_slug in audio_slugs:
                    p.post_type = 'audio'
                else:
                    p.post_type = 'article'
            db.session.commit()
            print(f"[MBC] Backfilled post_type for {len(needs_fix)} existing posts.")
    except Exception as _e:
        db.session.rollback()
        print(f"[MBC] post_type backfill skipped: {_e}")

# ── Jinja filters ─────────────────────────────────────────────
@app.template_filter('markdown')
def render_markdown(text):
    if not text: return ''
    html = markdown.markdown(text, extensions=['fenced_code', 'tables', 'nl2br'])
    return Markup(html)

@app.template_filter('striptags')
def strip_tags_filter(text):
    if not text: return ''
    return re.sub(r'<[^>]+>', '', str(text))

# ── Database Helpers ──────────────────────────────────────────
def get_all_posts(status='published'):
    q = Post.query.filter_by(post_type='article').order_by(Post.created_at.desc())
    if status != 'all':
        q = q.filter_by(status=status)

    posts = q.all()
    result = []
    for p in posts:
        author_display = p.author.display_name if p.author else (p.author_name or 'Admin')
        result.append({
            "id": p.id, "title": p.title, "slug": p.slug,
            "content": p.content, "excerpt": getattr(p, 'excerpt', None),
            "category_id": p.category_id,
            "category_name": p.category.name if p.category else None,
            "author_name": author_display,
            "featured_image": p.featured_image,
            "views": p.views or 0,
            "created_at": p.created_at
        })
    return result

def get_popular_posts(limit=5):
    posts = Post.query.order_by(Post.views.desc()).limit(limit).all()
    return [{"id": p.id, "title": p.title, "slug": p.slug,
             "views": p.views, "featured_image": p.featured_image} for p in posts]

def get_all_categories():
    try:
        return [{"id": c.id, "name": c.name, "slug": c.slug} for c in Category.query.all()]
    except Exception:
        return []

def get_analytics_summary():
    try:
        total_views = db.session.query(func.sum(Post.views)).scalar() or 0
        total_posts = Post.query.count()
        return {'total_views': total_views, 'posts': total_posts}
    except Exception:
        return {'total_views': 0, 'posts': 0}

def _extract_audio_url(content):
    if not content: return None
    # Pattern 1: <!-- AUDIO_URL: https://... -->
    m = re.search(r'<!--\s*AUDIO_URL:\s*(https?://[^\s>]+)\s*-->', content)
    if m: return m.group(1)
    # Pattern 2: HTML-encoded version (stored by CKEditor)
    m = re.search(r'&lt;!--\s*AUDIO_URL:\s*(https?://[^\s&]+)\s*--&gt;', content)
    if m: return m.group(1)
    # Pattern 3: bare .mp3/.m4a/.wav/.ogg URL anywhere in content
    m = re.search(r'(https?://[^\s"\'<>\[\]]+\.(?:mp3|m4a|wav|ogg))', content, re.IGNORECASE)
    if m: return m.group(1)
    return None


# In application.py, replace the get_episode_audio route:
@app.route('/api/audio/<int:post_id>')
def get_episode_audio(post_id):
    post = Post.query.get_or_404(post_id)
    audio_url = _extract_audio_url(post.content)
    if not audio_url:
        return jsonify({'audio_url': None, 'error': 'No audio file attached to this post yet.'}), 200
    return jsonify({'audio_url': audio_url})

@app.route('/audio/stream/<int:post_id>')
def audio_stream(post_id):
    post = Post.query.get_or_404(post_id)
    audio_url = _extract_audio_url(post.content)
    
    if not audio_url:
        return ('No audio found', 404)
        
    range_header = request.headers.get('Range')
    req_headers = {'User-Agent': 'Mozilla/5.0 (compatible; MBC-Proxy/1.0)'}
    if range_header:
        req_headers['Range'] = range_header
    try:
        r = requests.get(audio_url, headers=req_headers, stream=True,
                         timeout=15, allow_redirects=True)
        if r.status_code in (403, 302, 301) or r.status_code >= 400:
            return redirect(audio_url, code=302)
    except Exception:
        return redirect(audio_url, code=302)

    resp_headers = {
        'Content-Type': r.headers.get('Content-Type', 'audio/mpeg'),
        'Accept-Ranges': 'bytes',
        'Cache-Control': 'public, max-age=3600',
        'Access-Control-Allow-Origin': '*',
    }
    if 'Content-Length' in r.headers:
        resp_headers['Content-Length'] = r.headers['Content-Length']
    if 'Content-Range' in r.headers:
        resp_headers['Content-Range'] = r.headers['Content-Range']
    status = r.status_code if r.status_code in (200, 206) else 200
    return Response(
        stream_with_context(r.iter_content(chunk_size=65536)),
        status=status, headers=resp_headers
    )
    
@app.context_processor
def inject_globals():
    return dict(categories=get_all_categories())

# ══════════════════════════════════════════════════════════════
# PUBLIC HUB CONTROLLER ENDPOINTS
# ══════════════════════════════════════════════════════════════
@app.route('/')
def home():
    all_posts  = get_all_posts()
    popular    = get_popular_posts(5)
    categories = get_all_categories()
    center_col = all_posts if len(all_posts) > 0 else None
    left_col   = all_posts[1:3] if len(all_posts) > 2 else []
    right_col  = all_posts[3:7] if len(all_posts) > 6 else []
    grid_posts = all_posts[7:11] if len(all_posts) > 7 else all_posts[0:4]
    return render_template('home.html',
        center_col=center_col, left_col=left_col,
        right_col=right_col, grid_posts=grid_posts,
        popular_posts=popular, categories=categories)

@app.route('/audio')
def audio_categories():
    audio_cats   = Category.query.filter(Category.slug.in_(AUDIO_CATEGORY_SLUGS)).all()
    # FIX: Strictly query only 'audio'
    recent_posts = Post.query.filter_by(
        status='published', post_type='audio'
    ).order_by(Post.created_at.desc()).all()
    
    # FIX: Grab the featured post safely using .first()
    featured_post = Post.query.filter_by(
        status='published', post_type='audio'
    ).order_by(Post.created_at.desc()).first()
    
    return render_template('audio.html',
        categories=audio_cats, featured_post=featured_post, recent_posts=recent_posts)

@app.route('/audio/<string:slug>')
def audio_category(slug):
    cat          = Category.query.filter_by(slug=slug).first_or_404()
    audio_cats   = Category.query.filter(Category.slug.in_(AUDIO_CATEGORY_SLUGS)).all()
    # FIX: Strictly query only 'audio'
    recent_posts = Post.query.filter_by(
        status='published', post_type='audio', category_id=cat.id
    ).order_by(Post.created_at.desc()).all()
    
    # FIX: Grab the featured post safely using .first()
    featured_post = Post.query.filter_by(
        status='published', post_type='audio', category_id=cat.id
    ).order_by(Post.created_at.desc()).first()
    
    return render_template('audio.html',
        categories=audio_cats, featured_post=featured_post,
        recent_posts=recent_posts, active_cat=slug)

@app.route('/video')
def video_categories():
    video_cats    = Category.query.filter(Category.slug.in_(VIDEO_CATEGORY_SLUGS)).all()
    
    recent_posts  = Post.query.filter_by(
        status='published', post_type='video'
    ).order_by(Post.created_at.desc()).all()
    
    # FIX: Grab the featured post safely using .first() instead of slicing
    featured_post = Post.query.filter_by(
        status='published', post_type='video'
    ).order_by(Post.created_at.desc()).first()
    
    return render_template(
        'video.html',
        categories=video_cats,
        featured_post=featured_post,
        recent_posts=recent_posts
    )

@app.route('/video/<string:slug>')
def video_category(slug):
    cat          = Category.query.filter_by(slug=slug).first_or_404()
    video_cats   = Category.query.filter(Category.slug.in_(VIDEO_CATEGORY_SLUGS)).all()
    
    recent_posts = Post.query.filter_by(
        status='published', post_type='video', category_id=cat.id
    ).order_by(Post.created_at.desc()).all()
    
    # FIX: Grab the featured post safely using .first() instead of slicing
    featured_post = Post.query.filter_by(
        status='published', post_type='video', category_id=cat.id
    ).order_by(Post.created_at.desc()).first()
    
    return render_template(
        'video.html',
        categories=video_cats,
        featured_post=featured_post,
        recent_posts=recent_posts,
        active_cat=slug
    )

def _get_related_posts(post_obj, limit=4):
    q = Post.query.filter(
        Post.status == 'published',
        Post.id != post_obj.id,
        Post.post_type == post_obj.post_type # Ensure related posts match type
    )
    if post_obj.category_id:
        q = q.filter_by(category_id=post_obj.category_id)
    return q.order_by(Post.created_at.desc()).limit(limit).all()

def _extract_source_link(content):
    patterns = [
        r'\[Read (?:full )?article on ([^\]]+?)(?:\s*→)?\]\((https?://[^\)]+)\)',
        r'\[Read (?:more|full story)[^\]]*\]\((https?://[^\)]+)\)',
        r'Read (?:the )?full article (?:at|on) (https?://\S+)',
        r'Source:\s*(https?://\S+)',
        r'\[Source\]\((https?://[^\)]+)\)',
    ]
    for pat in patterns:
        m = re.search(pat, content, re.IGNORECASE)
        if m:
            url = m.group(2) if len(m.groups()) >= 2 else m.group(1)
            name = m.group(1) if len(m.groups()) >= 2 else ''
            if not name or name.startswith('http'):
                domain_m = re.search(r'https?://(?:www\.)?([^/]+)', url)
                name = domain_m.group(1) if domain_m else 'original source'
            clean = content[:m.start()].rstrip() + '\n' + content[m.end():].lstrip()
            return clean.strip(), url.strip(), name.strip()
    return content, None, None

def _detect_broken_video(content):
    if '<iframe' not in content and 'video-embed-container' not in content:
        return False
    broken_patterns = [
        r'src=[\"\'](\s*|about:blank)[\"\']',
        r'youtube\.com/embed/\s*[\"\']',
        r'src=[\"\'][\"\']',
    ]
    for pat in broken_patterns:
        if re.search(pat, content, re.IGNORECASE):
            return True
    return False

@app.route('/post/<slug>')
def post(slug):
    post = Post.query.filter_by(slug=slug).first_or_404()

    post.views = (post.views or 0) + 1
    try:
        db.session.commit()
    except Exception:
        db.session.rollback()

    popular       = get_popular_posts(5)
    related_posts = _get_related_posts(post, limit=4)

    # FIX: Strictly rely ONLY on post_type. No legacy category fallbacks!
    _pt      = post.post_type or 'article'
    is_video = (_pt == 'video')
    is_audio = (_pt == 'audio')

    audio_url     = None
    clean_content = post.content or ''

    # Detect if content is just the excerpt repeated
    _excerpt_is_content = False
    if post.excerpt and clean_content:
        exc_norm = ' '.join(post.excerpt.strip().split()).lower()[:80]
        cnt_norm = ' '.join(clean_content.strip().split()).lower()[:80]
        if exc_norm and cnt_norm.startswith(exc_norm[:60]):
            _excerpt_is_content = True

    def _structure_content(text):
        """Convert flat scraped text into structured HTML with
        styled paragraphs, pull quotes, and visual rhythm."""
        if not text: return text
        if '<p>' in text or '<div' in text: return text
        if text.lstrip().startswith('#'): return text  # markdown, leave for filter

        text = text.replace('\r\n', '\n').replace('\r', '\n')

        if '\n\n' in text:
            paras = [p.strip() for p in text.split('\n\n') if p.strip()]
        else:
            paras = [p.strip() for p in text.split('\n') if p.strip()]

        if not paras:
            return text

        parts = []
        for i, para in enumerate(paras):
            if re.match(r'\[Read .+\]\(https?://', para, re.IGNORECASE):
                continue
            # Lead paragraph - larger
            if i == 0:
                parts.append(
                    f'<p class="art-lead">{para}</p>'
                )
            # Pull quote - short para with a quote or attribution
            elif len(para) < 220 and (
                para.startswith(('"', '‘', '“')) or
                (' said ' in para.lower() and len(para) < 180) or
                para.lower().startswith('according to')
            ):
                parts.append(
                    f'<blockquote class="art-quote"><p>{para}</p></blockquote>'
                )
            # Normal paragraph
            else:
                parts.append(f'<p>{para}</p>')

        return '\n'.join(parts)

    if not is_video and not is_audio:
        clean_content = _structure_content(clean_content)

    clean_content, source_url, source_name = _extract_source_link(clean_content)

    if is_audio:
        audio_url = _extract_audio_url(clean_content)
        if audio_url:
            # Strip all 3 comment variants and bare URL from visible content
            clean_content = re.sub(r'<!--\s*AUDIO_URL:\s*https?://[^\s>]+\s*-->\n?', '', clean_content)
            clean_content = re.sub(r'&lt;!--\s*AUDIO_URL:\s*https?://[^\s&]+\s*--&gt;\n?', '', clean_content)
            clean_content = clean_content.replace(audio_url, '')

    video_url    = None
    broken_video = False
    if is_video:
        _pat = re.compile(r'<div[^>]*video-embed-container', re.IGNORECASE)
        _m   = _pat.search(clean_content)
        if _m:
            _start = _m.start()
            _pos   = clean_content.index('>', _m.end()) + 1
            _depth = 1
            while _pos < len(clean_content) and _depth > 0:
                _o = clean_content.find('<div',  _pos)
                _c = clean_content.find('</div>', _pos)
                if _c == -1:
                    break
                if _o != -1 and _o < _c:
                    _depth += 1
                    _pos    = _o + 4
                else:
                    _depth -= 1
                    _pos    = _c + 6
            extracted_video  = clean_content[_start:_pos]
            clean_content    = clean_content[:_start] + clean_content[_pos:]
            broken_video     = _detect_broken_video(extracted_video)
            if not broken_video:
                video_url = extracted_video

    word_count   = len(re.sub(r'<[^>]+>', '', clean_content).split())
    is_truncated = word_count < 80 and source_url

    post.content = clean_content

    return render_template(
        'post.html',
        post          = post,
        is_video      = is_video,
        is_audio      = is_audio,
        audio_url     = audio_url,
        video_url     = video_url,
        broken_video  = broken_video,
        popular_posts = popular,
        related_posts = related_posts,
        source_url    = source_url,
        source_name   = source_name,
        is_truncated  = is_truncated,
    )

# ── AI ENGINE ROUTES ──────────────────────────────────────────
@app.route('/ai-assistant')
def ai_assistant():
    return render_template('ai_chatbot.html')

@app.route('/api/ai/chat', methods=['POST'])
def api_ai_chat():
    data         = request.get_json() or {}
    user_message = data.get('message', '').strip()
    if not user_message:
        return jsonify({'response': 'Payload message content blank.'}), 400
    try:
        result = ai_service.process_query(user_message)
        return jsonify(result)
    except Exception as e:
        return jsonify({
            'response': f'🤖 Engine error mapping context: {str(e)}',
            'images': [], 'video_links': {}
        }), 500

@app.route('/category/<slug>')
def category(slug):
    cat_obj = Category.query.filter_by(slug=slug).first_or_404()
    posts   = Post.query.filter_by(
        category_id=cat_obj.id, status='published'
    ).order_by(Post.created_at.desc()).all()
    # Sort by views in Python so NULL views never cause a Jinja2 error
    posts = sorted(posts, key=lambda p: (p.views or 0), reverse=True)
    return render_template(
        'category.html',
        category   = cat_obj,
        posts      = posts,
        categories = get_all_categories()
    )

@app.route('/search')
def search():
    q = request.args.get('q', '').strip()
    if not q: return redirect(url_for('home'))
    results = Post.query.filter(
        Post.status == 'published',
        (Post.title.ilike(f'%{q}%') | Post.content.ilike(f'%{q}%'))
    ).order_by(Post.created_at.desc()).limit(40).all()
    return render_template('search.html', query=q, results=results)

# ══════════════════════════════════════════════════════════════
# BACKEND ADMINISTRATIVE MANAGEMENT CONTROLLERS
# ══════════════════════════════════════════════════════════════

@app.route('/admin/login', methods=['GET', 'POST'])
def admin_login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        user = User.query.filter_by(username=username).first()
        if user and user.check_password(password):
            login_user(user)
            flash('Welcome back!', 'success')
            next_page = request.args.get('next')
            return redirect(next_page or url_for('admin_panel'))
        flash('Invalid username or password.', 'error')
    return render_template('admin_login.html')

@app.route('/admin/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        email    = request.form.get('email', '').strip()
        password = request.form.get('password', '')

        if not username or not email or not password:
            flash('All fields are required.', 'error')
            return render_template('signup.html', form_username=username, form_email=email)

        if User.query.filter_by(username=username).first():
            flash(f'Username "{username}" is already taken. Please choose a different one.', 'error')
            return render_template('signup.html', form_username='', form_email=email)

        if User.query.filter_by(email=email).first():
            flash(f'Email "{email}" is already registered. Try signing in instead.', 'error')
            return render_template('signup.html', form_username=username, form_email='')

        is_first_user = User.query.count() == 0
        new_user = User(username=username, email=email, is_admin=is_first_user)
        new_user.set_password(password)
        db.session.add(new_user)
        db.session.commit()

        email_html = f"""
        <div style="font-family: sans-serif; padding: 20px;">
            <h2>Welcome to MBC Network, {username}!</h2>
            <p>Your broadcast management account has been successfully created.</p>
            <p>You can now log in to the dashboard and start publishing video and audio content.</p>
        </div>
        """
        send_email("Your MBC Account has been created", [email], email_html)

        login_user(new_user)
        flash('Account created! Welcome email sent.', 'success')
        return redirect(url_for('admin_panel'))

    return render_template('signup.html')

@app.route('/admin')
@login_required
def admin_panel():
    all_posts = Post.query.order_by(Post.created_at.desc()).all()

    for p in all_posts:
        p._post_type = p.post_type or 'article'

    total_articles = sum(1 for p in all_posts if p._post_type == 'article')
    total_videos   = sum(1 for p in all_posts if p._post_type == 'video')
    total_audio    = sum(1 for p in all_posts if p._post_type == 'audio')
    total_drafts   = sum(1 for p in all_posts if p.status == 'draft')

    analytics = get_analytics_summary()
    return render_template(
        'admin_panel.html',
        posts          = all_posts,
        total_views    = analytics['total_views'],
        total_posts    = len(all_posts),
        total_articles = total_articles,
        total_videos   = total_videos,
        total_audio    = total_audio,
        total_drafts   = total_drafts,
    )

@app.route('/subscribe', methods=['POST'])
def subscribe():
    email = request.form.get('email', '').strip()
    if not email:
        return jsonify({'status': 'error', 'message': 'Email required'}), 400
    existing = Subscriber.query.filter_by(email=email).first()
    if existing:
        return jsonify({'status': 'success', 'message': 'Already subscribed!'})
    new_sub = Subscriber(email=email, status='active')
    db.session.add(new_sub)
    db.session.commit()
    return jsonify({'status': 'success', 'message': 'Subscribed successfully!'})

@app.route('/admin/broadcast', methods=['GET', 'POST'])
@login_required
def broadcast_news():
    if request.method == 'POST':
        title          = request.form.get('title', '').strip()
        content        = request.form.get('content', '').strip()
        featured_image = request.form.get('featured_image', '').strip()
        excerpt        = request.form.get('excerpt', '').strip()
        category_id    = request.form.get('category_id', type=int)
        status         = request.form.get('status', 'published')
        c_type         = request.form.get('_ctype', 'article')   

        if not title or not content:
            flash('Title and content are mandatory.', 'error')
            return redirect(url_for('broadcast_news'))

        if c_type == 'video':
            video_embed_html = ""
            video_file = request.files.get('video_file')
            video_url  = request.form.get('video_url', '').strip()

            IFRAME_ATTRS = 'allow="autoplay; fullscreen; picture-in-picture" allowfullscreen frameborder="0"'

            if video_file and video_file.filename != '':
                filename        = secure_filename(video_file.filename)
                unique_filename = f"{datetime.utcnow().strftime('%Y%m%d%H%M%S')}_{filename}"
                file_path       = os.path.join(app.config['UPLOAD_FOLDER'], unique_filename)
                video_file.save(file_path)
                file_url = url_for('static', filename=f'uploads/videos/{unique_filename}')
                video_embed_html = (
                    f'<div class="video-embed-container">'
                    f'<video controls playsinline poster="{featured_image}">'
                    f'<source src="{file_url}" type="video/mp4"></video>'
                    f'</div>\n\n'
                )

            elif video_url:
                if '<iframe' in video_url.lower():
                    video_embed_html = f'<div class="video-embed-container">{video_url}</div>\n\n'

                elif 'dailymotion.com' in video_url or 'dai.ly' in video_url:
                    dm_match = re.search(r'(?:video/|dai\.ly/)([a-zA-Z0-9]+)', video_url)
                    if dm_match:
                        dm_id = dm_match.group(1)
                        embed_src = (
                            f'https://www.dailymotion.com/embed/video/{dm_id}'
                            f'?autoplay=0&mute=0&sharing-enable=0&ui-logo=0&ui-start-screen-info=0'
                        )
                        video_embed_html = (
                            f'<div class="video-embed-container">'
                            f'<iframe src="{embed_src}" {IFRAME_ATTRS}></iframe>'
                            f'</div>\n\n'
                        )

                elif 'vimeo.com' in video_url:
                    vimeo_match = re.search(r'vimeo\.com/(?:video/)?(\d+)', video_url)
                    if vimeo_match:
                        vimeo_id  = vimeo_match.group(1)
                        embed_src = (
                            f'https://player.vimeo.com/video/{vimeo_id}'
                            f'?color=00e5ff&title=0&byline=0&portrait=0'
                        )
                        video_embed_html = (
                            f'<div class="video-embed-container">'
                            f'<iframe src="{embed_src}" {IFRAME_ATTRS}></iframe>'
                            f'</div>\n\n'
                        )

                elif 'streamable.com' in video_url:
                    streamable_match = re.search(r'streamable\.com/([a-zA-Z0-9]+)', video_url)
                    if streamable_match:
                        s_id      = streamable_match.group(1)
                        embed_src = f'https://streamable.com/e/{s_id}'
                        video_embed_html = (
                            f'<div class="video-embed-container">'
                            f'<iframe src="{embed_src}" {IFRAME_ATTRS}></iframe>'
                            f'</div>\n\n'
                        )

                elif 'rumble.com' in video_url:
                    rumble_match = re.search(r'rumble\.com/embed/([a-zA-Z0-9]+)', video_url)
                    if not rumble_match:
                        rumble_match = re.search(r'rumble\.com/([^/]+)\.html', video_url)
                    if rumble_match:
                        r_id      = rumble_match.group(1)
                        embed_src = f'https://rumble.com/embed/{r_id}/'
                        video_embed_html = (
                            f'<div class="video-embed-container">'
                            f'<iframe src="{embed_src}" {IFRAME_ATTRS}></iframe>'
                            f'</div>\n\n'
                        )

                elif 'archive.org' in video_url:
                    arc_match = re.search(r'archive\.org/(?:embed|details)/([^\s?&"\']+)', video_url)
                    if arc_match:
                        arc_id    = arc_match.group(1)
                        embed_src = f'https://archive.org/embed/{arc_id}'
                    else:
                        embed_src = video_url
                    video_embed_html = (
                        f'<div class="video-embed-container">'
                        f'<iframe src="{embed_src}" {IFRAME_ATTRS}></iframe>'
                        f'</div>\n\n'
                    )

                elif 'youtube.com' in video_url or 'youtu.be' in video_url:
                    yt_match = re.search(
                        r'(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/embed/)([a-zA-Z0-9_-]{11})',
                        video_url
                    )
                    if yt_match:
                        yt_id     = yt_match.group(1)
                        embed_src = f'https://www.youtube.com/embed/{yt_id}?rel=0'
                        video_embed_html = (
                            f'<div class="video-embed-container">'
                            f'<iframe src="{embed_src}" {IFRAME_ATTRS}></iframe>'
                            f'</div>\n\n'
                        )
                    else:
                        flash('Could not extract YouTube video ID. Check the link and try again.', 'error')
                        return redirect(url_for('broadcast_news'))

                else:
                    video_embed_html = (
                        f'<div class="video-embed-container">'
                        f'<iframe src="{video_url}" {IFRAME_ATTRS}></iframe>'
                        f'</div>\n\n'
                    )

            content = video_embed_html + content

        elif c_type == 'audio':
            audio_url = request.form.get('audio_url', '').strip()
            if audio_url:
                content = f"<!-- AUDIO_URL: {audio_url} -->\n\n" + content

        base_slug = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')
        slug, counter = base_slug, 1
        while Post.query.filter_by(slug=slug).first():
            slug = f"{base_slug}-{counter}"
            counter += 1

        new_post = Post(
            title=title, slug=slug, content=content, excerpt=excerpt or None,
            featured_image=featured_image or None, category_id=category_id,
            author_id=current_user.id, author_name=current_user.username,
            status=status,
            post_type=c_type   
        )
        db.session.add(new_post)
        db.session.commit()
        flash('Broadcast content published successfully.', 'success')
        return redirect(url_for('admin_panel'))

    return render_template('admin_add_post.html', categories=get_all_categories())

@app.route('/admin/post/<int:post_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_post(post_id):
    post = Post.query.get_or_404(post_id)
    if request.method == 'POST':
        post.title          = request.form.get('title', '').strip()
        content             = request.form.get('content', '').strip() # Grab content
        post.excerpt        = request.form.get('excerpt', '').strip() or None
        post.featured_image = request.form.get('image', '').strip() or None
        post.category_id    = request.form.get('category_id', type=int)
        post.status         = request.form.get('status', 'published')
        post.is_breaking    = bool(request.form.get('is_breaking'))
        
        new_type = request.form.get('post_type', '').strip()
        if new_type in ('article', 'video', 'audio'):
            post.post_type = new_type

        # FIX: Actually save the audio URL when editing!
        audio_url = request.form.get('audio_url', '').strip()
        if post.post_type == 'audio' and audio_url:
            # Remove any old AUDIO_URL comment first, then prepend the fresh one
            content = re.sub(r'<!--\s*AUDIO_URL:\s*https?://[^\s>]+\s*-->\n?', '', content).strip()
            content = f"<!-- AUDIO_URL: {audio_url} -->\n\n" + content

        post.content = content # Save content back to database
        post.updated_at = datetime.utcnow()
        db.session.commit()
        flash('Post updated.', 'success')
        return redirect(url_for('admin_panel'))
    categories = get_all_categories()
    return render_template('admin_edit_post.html', post=post, categories=categories)

@app.route('/admin/post/<int:post_id>/delete', methods=['POST'])
@login_required
def delete_post(post_id):
    post = Post.query.get_or_404(post_id)
    db.session.delete(post)
    db.session.commit()
    flash('Post deleted.', 'success')
    return redirect(url_for('admin_panel'))

@app.route('/admin/categories', methods=['GET', 'POST'])
@login_required
def admin_categories():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
        if not name:
            flash('Category name required.', 'error')
        elif Category.query.filter_by(slug=slug).first():
            flash('Category already exists.', 'error')
        else:
            db.session.add(Category(name=name, slug=slug))
            db.session.commit()
            flash(f'Category "{name}" added.', 'success')
        return redirect(url_for('admin_categories'))
    cats = Category.query.order_by(Category.name).all()
    return render_template('admin_categories.html', categories=cats)

@app.route('/admin/categories/edit/<int:cat_id>', methods=['POST'])
@login_required
def admin_edit_category(cat_id):
    cat      = Category.query.get_or_404(cat_id)
    new_name = request.form.get('name', '').strip()
    if new_name:
        cat.name = new_name
        cat.slug = re.sub(r'[^a-z0-9]+', '-', new_name.lower()).strip('-')
        db.session.commit()
        flash(f'Category updated to "{new_name}".', 'success')
    else:
        flash('Category name cannot be blank.', 'error')
    return redirect(url_for('admin_categories'))

@app.route('/admin/categories/delete/<int:cat_id>')
@login_required
def admin_delete_category(cat_id):
    cat  = Category.query.get_or_404(cat_id)
    name = cat.name
    db.session.delete(cat)
    db.session.commit()
    flash(f'Category "{name}" deleted.', 'success')
    return redirect(url_for('admin_categories'))

@app.route('/admin/logout')
@login_required
def admin_logout():
    logout_user()
    flash('Session ended securely.', 'success')
    return redirect(url_for('admin_login'))

@app.route('/login', methods=['GET', 'POST'])
def public_login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        user = User.query.filter_by(username=username).first()
        if user and user.check_password(password):
            login_user(user)
            flash(f'Welcome back, {username}!', 'success')
            if user.is_admin:
                return redirect(url_for('admin_panel'))
            return redirect(url_for('home'))
        flash('Invalid credentials.', 'error')
    return render_template('login.html')

@app.route('/logout')
@login_required
def public_logout():
    logout_user()
    flash('You have been logged out.', 'success')
    return redirect(url_for('home'))

# ══════════════════════════════════════════════════════════════
# LIVE NEWS FEED  —  /news  +  /api/news/live
# ══════════════════════════════════════════════════════════════

LIVE_NEWS_POLL_MS = 3 * 60 * 1000

def _time_ago(dt):
    diff = int((datetime.utcnow() - dt).total_seconds())
    if diff < 60:    return "Just now"
    if diff < 3600:  return f"{diff // 60}m ago"
    if diff < 86400: return f"{diff // 3600}h ago"
    return dt.strftime("%d %b")

@app.route('/news')
def live_news():
    page          = request.args.get('page', 1, type=int)
    per_page      = 20
    category_slug = request.args.get('cat', None)

    # FIX: Strictly query only 'article'
    q = Post.query.filter_by(status='published', post_type='article')

    # Always exclude junk authors from news page
    q = q.filter(~Post.author_name.ilike('%newswire%'))
    q = q.filter(~Post.author_name.ilike('%prnewswire%'))
    q = q.filter(~Post.author_name.ilike('%businesswire%'))
    q = q.filter(~Post.author_name.ilike('%globenewswire%'))

    if category_slug == '__breaking__':
        q = q.filter_by(is_breaking=True)
    elif category_slug:
        cat_obj = Category.query.filter_by(slug=category_slug).first()
        if cat_obj:
            q = q.filter_by(category_id=cat_obj.id)

    paginated  = q.order_by(Post.created_at.desc()).paginate(
        page=page, per_page=per_page, error_out=False
    )
    posts      = paginated.items
    categories = get_all_categories()

    ticker_posts = (
        Post.query
        .filter_by(status='published', post_type='article', is_breaking=True)
        .order_by(Post.created_at.desc())
        .limit(10).all()
    ) or posts[:8]

    return render_template(
        'news.html',
        posts        = posts,
        ticker_posts = ticker_posts,
        pagination   = paginated,
        categories   = categories,
        active_cat   = category_slug,
        poll_ms      = LIVE_NEWS_POLL_MS,
    )

@app.route('/api/news/search')
def api_news_search():
    q     = request.args.get('q', '').strip()
    limit = request.args.get('limit', 10, type=int)

    if not q:
        return jsonify({'results': [], 'query': q})

    term = f'%{q}%'
    posts = (
        Post.query
        .filter(
            Post.status == 'published',
            db.or_(
                Post.title.ilike(term),
                Post.excerpt.ilike(term),
                Post.content.ilike(term),
            )
        )
        .order_by(Post.created_at.desc())
        .limit(limit)
        .all()
    )

    return jsonify({
        'query': q,
        'results': [
            {
                'id':             p.id,
                'title':          p.title,
                'slug':           p.slug,
                'excerpt':        (p.excerpt or '')[:160],
                'featured_image': p.featured_image or '',
                'category_name':  p.category.name if p.category else 'General',
                'category_slug':  p.category.slug if p.category else '',
                'url':            url_for('post', slug=p.slug),
                'time_ago':       _time_ago(p.created_at),
                'iso':            p.created_at.isoformat(),
            }
            for p in posts
        ]
    })

@app.after_request
def add_cache_headers(response):
    path = request.path
    if path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    elif path.startswith('/news') or path.startswith('/post'):
        if response.status_code == 200:
            response.headers['Cache-Control'] = 'public, max-age=300, stale-while-revalidate=60'
    elif path.startswith('/static/'):
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    return response

import time

# ── JUNK-SOURCE BLOCKLIST (clean_junk_posts.py) ───────────────────────────
import urllib.parse as _urlparse

BLOCKED_INGESTION_SOURCES = {
    "parkeschampionpost.com.au", "forbesadvocate.com.au",
    "centralwesterndaily.com.au", "dailyadvertiser.com.au",
    "riverineleader.com.au", "maitlandmercury.com.au",
    "thedailyexaminer.com.au", "northerndailyleader.com.au",
    "xsolla.com", "bluealp.com", "bluealpine.com",
    "plasticsnews.com", "recyclingtoday.com", "rubbernews.com",
}
_MIN_IMG_W, _MIN_IMG_H = 300, 200

def _is_blocked_source(url_or_domain: str) -> bool:
    if not url_or_domain:
        return False
    try:
        host = _urlparse.urlparse(url_or_domain).netloc or url_or_domain
    except Exception:
        host = url_or_domain
    host = host.lower().lstrip("www.")
    return any(host == d or host.endswith("." + d) for d in BLOCKED_INGESTION_SOURCES)

def _image_ok(image_url: str) -> bool:
    import re as _re
    if not image_url:
        return False
    low = image_url.lower()
    junk = ("thumbnail_small", "icon_", "_icon.", "logo_", "_logo.",
            "placeholder", "noimage", "no-image", "no_image")
    if any(k in low for k in junk):
        return False
    qs = _urlparse.urlparse(image_url).query
    p  = _urlparse.parse_qs(qs)
    w  = int((p.get("w") or p.get("width")  or [0])[0] or 0)
    h  = int((p.get("h") or p.get("height") or [0])[0] or 0)
    if w and w < _MIN_IMG_W: return False
    if h and h < _MIN_IMG_H: return False
    m = _re.search(r"[/_]?(\d{2,4})x(\d{2,4})[/_.]", image_url)
    if m and (int(m.group(1)) < _MIN_IMG_W or int(m.group(2)) < _MIN_IMG_H):
        return False
    return True
# ── END BLOCKLIST ──────────────────────────────────────────────────────────

@app.route('/api/news/stream')
def news_stream():
    def generate():
        # FIX: Strictly query only 'article'
        last_id = (
            Post.query
            .filter_by(status='published', post_type='article')
            .order_by(Post.id.desc())
            .first()
        )
        last_id = last_id.id if last_id else 0

        while True:
            # FIX: Strictly query only 'article'
            new_posts = (
                Post.query
                .filter(Post.status == 'published', Post.post_type == 'article', Post.id > last_id)
                .order_by(Post.created_at.desc())
                .limit(5).all()
            )
            if new_posts:
                last_id = new_posts[0].id
                import json


                data = json.dumps([{
                    'id':             p.id,
                    'title':          p.title,
                    'url':            url_for('post', slug=p.slug, _external=True),
                    'category_name':  p.category.name if p.category else 'General',
                    'is_breaking':    bool(p.is_breaking),
                    'time_ago':       _time_ago(p.created_at),
                } for p in new_posts])
                yield f'data: {data}\n\n'
            else:
                yield ': heartbeat\n\n'
            time.sleep(30)

    return Response(
        stream_with_context(generate()),
        mimetype='text/event-stream',
        headers={
            'Cache-Control': 'no-cache',
            'X-Accel-Buffering': 'no',
        }
    )

# ── FORGOT PASSWORD ───────────────────────────────────────────
@app.route('/forgot-password', methods=['GET', 'POST'])
def forgot_password():
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        user  = User.query.filter_by(email=email).first()

        if user:
            token  = secrets.token_urlsafe(32)
            expiry = datetime.utcnow() + timedelta(hours=1)
            user.reset_token  = token
            user.reset_expiry = expiry
            db.session.commit()

            reset_url = f"{SITE_URL}/reset-password/{token}"
            email_html = f"""
            <div style="font-family: Arial, sans-serif; background:#0d0d0d; padding:0; margin:0;">
              <table width="100%" cellpadding="0" cellspacing="0" style="background:#0d0d0d; padding:40px 0;">
                <tr><td align="center">
                  <table width="480" cellpadding="0" cellspacing="0"
                         style="background:#161616; border:1px solid #2a2a2a;
                                border-top:3px solid #00e5ff; border-radius:4px; padding:40px;">
                    <tr><td>
                      <h2 style="color:#fff;font-size:22px;margin:0 0 10px;">Reset Your Password</h2>
                      <p style="color:#888;font-size:14px;margin:0 0 24px;line-height:1.6;">
                        Hi {user.display_name},<br>
                        We received a request to reset the password for your MBC account.
                        This link expires in <strong style="color:#fff;">1 hour</strong>.
                      </p>
                      <table cellpadding="0" cellspacing="0" style="margin:0 0 28px;">
                        <tr>
                          <td style="background:#00e5ff; border-radius:4px; padding:0;">
                            <a href="{reset_url}"
                               style="display:inline-block;background:#00e5ff;color:#000;
                                      font-weight:800;font-size:15px;text-decoration:none;
                                      padding:14px 32px;border-radius:4px;">
                              Reset Password
                            </a>
                          </td>
                        </tr>
                      </table>
                      <p style="color:#555;font-size:12px;line-height:1.6;margin:0 0 8px;">
                        If the button doesn't work, copy and paste this link:
                      </p>
                      <p style="color:#00e5ff;font-size:12px;word-break:break-all;margin:0 0 24px;">
                        {reset_url}
                      </p>
                      <hr style="border:none;border-top:1px solid #2a2a2a;margin:0 0 20px;">
                      <p style="color:#555;font-size:12px;margin:0;">
                        If you did not request a password reset, you can safely ignore this email.<br><br>
                        - The MBC Team
                      </p>
                    </td></tr>
                  </table>
                </td></tr>
              </table>
            </div>
            """
            send_email("Reset your MBC password", [email], email_html)

        flash(
            'If that email is registered with MBC, you will receive a password reset link shortly.',
            'success'
        )
        return redirect(url_for('forgot_password'))

    return render_template('forgot_password.html')

@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    user = User.query.filter_by(reset_token=token).first()

    if not user or not user.reset_expiry or user.reset_expiry < datetime.utcnow():
        flash('This password reset link is invalid or has expired. Please request a new one.', 'error')
        return redirect(url_for('forgot_password'))

    if request.method == 'POST':
        password         = request.form.get('password', '')
        confirm_password = request.form.get('confirm_password', '')

        if len(password) < 8:
            flash('Password must be at least 8 characters.', 'error')
            return render_template('reset_password.html', token=token)

        if password != confirm_password:
            flash('Passwords do not match.', 'error')
            return render_template('reset_password.html', token=token)

        user.set_password(password)
        user.reset_token  = None
        user.reset_expiry = None
        db.session.commit()

        email_html = f"""
        <div style="font-family:Arial,sans-serif;background:#0d0d0d;padding:40px;">
          <div style="max-width:480px;margin:0 auto;background:#161616;border:1px solid #2a2a2a;
                      border-top:3px solid #00e5ff;border-radius:4px;padding:36px;">
            <h2 style="color:#fff;margin:0 0 12px;">Password Changed Successfully</h2>
            <p style="color:#888;font-size:14px;line-height:1.6;margin:0 0 20px;">
              Hi {user.display_name},<br>
              Your MBC account password has been updated.
            </p>
            <a href="{SITE_URL}/login"
               style="display:inline-block;background:#00e5ff;color:#000;font-weight:800;
                      font-size:14px;text-decoration:none;padding:12px 28px;border-radius:4px;">
              Sign In
            </a>
            <p style="color:#555;font-size:12px;margin:24px 0 0;">
              If you did not make this change, contact MBC support immediately.
            </p>
          </div>
        </div>
        """
        send_email("Your MBC password has been changed", [user.email], email_html)

        flash('Your password has been reset successfully. You can now sign in.', 'success')
        return redirect(url_for('public_login'))

    return render_template('reset_password.html', token=token)

@app.route('/register', methods=['GET', 'POST'])
def public_register():
    if request.method == 'POST':
        username   = request.form.get('username', '').strip()
        email      = request.form.get('email', '').strip()
        password   = request.form.get('password', '')
        first_name = request.form.get('first_name', '').strip()
        last_name  = request.form.get('last_name', '').strip()

        if User.query.filter(
            (User.username == username) | (User.email == email)
        ).first():
            flash('Username or Email already exists.', 'error')
            return redirect(url_for('public_register'))

        new_user = User(
            username=username, email=email, is_admin=False,
            first_name=first_name or None, last_name=last_name or None
        )
        new_user.set_password(password)
        db.session.add(new_user)
        db.session.commit()

        display = first_name or username
        email_html = f"""
        <div style="font-family:Arial,sans-serif;background:#0d0d0d;padding:40px;">
          <div style="max-width:480px;margin:0 auto;background:#161616;border:1px solid #2a2a2a;
                      border-top:3px solid #00e5ff;border-radius:4px;padding:36px;">
            <h2 style="color:#fff;margin:0 0 10px;">Welcome to MBC, {display}! 🎉</h2>
            <p style="color:#888;font-size:14px;line-height:1.6;margin:0 0 20px;">
              Your free MBC account is ready.
            </p>
            <a href="{SITE_URL}"
               style="display:inline-block;background:#00e5ff;color:#000;font-weight:800;
                      font-size:14px;text-decoration:none;padding:12px 28px;border-radius:4px;">
              Start Exploring
            </a>
          </div>
        </div>
        """
        send_email("Welcome to MBC Network", [email], email_html)

        login_user(new_user)
        flash('Welcome to MBC! Your account has been created.', 'success')
        return redirect(url_for('home'))

    return render_template('register.html')

@app.route('/join', methods=['GET', 'POST'])
def join_free():
    if current_user.is_authenticated:
        return redirect(url_for('home'))

    if request.method == 'POST':
        username     = request.form.get('username', '').strip()
        email        = request.form.get('email', '').strip()
        password     = request.form.get('password', '')
        first_name   = request.form.get('first_name', '').strip()
        last_name    = request.form.get('last_name', '').strip()
        creator_type = request.form.get('creator_type', 'writer').strip()

        if not username or not email or not password:
            flash('Username, email and password are required.', 'error')
            return render_template('join_free.html')

        if len(password) < 8:
            flash('Password must be at least 8 characters.', 'error')
            return render_template('join_free.html')

        if User.query.filter(
            (User.username == username) | (User.email == email)
        ).first():
            flash('Username or email already exists.', 'error')
            return render_template('join_free.html')

        new_user = User(
            username     = username,
            email        = email,
            is_admin     = False,
            is_creator   = True,
            creator_type = creator_type,
            first_name   = first_name or None,
            last_name    = last_name or None
        )
        new_user.set_password(password)
        db.session.add(new_user)
        db.session.commit()

        display    = first_name or username
        email_html = f"""
        <div style="font-family:Arial,sans-serif;background:#0d0d0d;padding:40px;">
          <div style="max-width:480px;margin:0 auto;background:#161616;border:1px solid #2a2a2a;
                      border-top:3px solid #00e5ff;border-radius:4px;padding:36px;">
            <h2 style="color:#fff;margin:0 0 10px;">Welcome to MBC Creators, {display}! 🚀</h2>
            <p style="color:#888;font-size:14px;line-height:1.6;margin:0 0 6px;">
              You joined as a <strong style="color:#00e5ff;">{creator_type.capitalize()}</strong>.
            </p>
            <a href="{SITE_URL}"
               style="display:inline-block;background:#00e5ff;color:#000;font-weight:800;
                      font-size:14px;text-decoration:none;padding:12px 28px;
                      border-radius:4px;margin-top:16px;">
              Start Creating →
            </a>
          </div>
        </div>
        """
        send_email("Welcome to MBC Creators!", [email], email_html)

        login_user(new_user)
        flash(f'Welcome to MBC Creators, {display}! Start publishing today.', 'success')
        return redirect(url_for('home'))

    return render_template('join_free.html')

if __name__ == '__main__':
    app.run(debug=True)