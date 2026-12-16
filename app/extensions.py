"""
app/extensions.py
=================

Flask extension singletons, created unbound and attached to the app inside
create_app(). Keeping them in their own module avoids circular imports
(models import `db`, the factory imports models).
"""

from flask_login import LoginManager
from flask_sqlalchemy import SQLAlchemy
from flask_wtf import CSRFProtect

db = SQLAlchemy()
csrf = CSRFProtect()

login_manager = LoginManager()
login_manager.login_view = "auth.login"            # redirect target for @login_required
login_manager.login_message_category = "warning"
login_manager.session_protection = "strong"        # invalidate session on IP/UA change
