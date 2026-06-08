import os

class Config:
    """MBC Application Base Configuration."""
    # Security Key
    SECRET_KEY = os.environ.get('SECRET_KEY') or 'dev-secret-key-change-in-production'
    DEBUG = os.environ.get('DEBUG') or True
    
    # Upload limits and paths
    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16MB max upload limit
    UPLOAD_FOLDER = os.path.join(os.getcwd(), 'static', 'uploads')
    
    # Allowed extensions for any future image uploads
    ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
    
    # Global Site Settings
    BLOG_TITLE = "MBC Network"
    BLOG_DESCRIPTION = "Media Broadcast Centre Platform"
    POSTS_PER_PAGE = 12