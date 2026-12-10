from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from .config import settings

# Create database engine
# Fix for Railway's postgres:// URLs which SQLAlchemy doesn't like
sqlalchemy_database_url = settings.DATABASE_URL
if sqlalchemy_database_url and sqlalchemy_database_url.startswith("postgres://"):
    sqlalchemy_database_url = sqlalchemy_database_url.replace("postgres://", "postgresql://", 1)

# Create database engine
engine = create_engine(
    sqlalchemy_database_url,
    connect_args={"check_same_thread": False} if "sqlite" in sqlalchemy_database_url else {}
)

# Create session factory
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# Base class for models
Base = declarative_base()


def get_db():
    """Dependency for getting database sessions"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db():
    """Initialize database tables"""
    from . import models  # noqa: F401 - registers the tables
    Base.metadata.create_all(bind=engine)
