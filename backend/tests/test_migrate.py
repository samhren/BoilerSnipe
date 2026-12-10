"""Tests for the seats_available -> seats_enrolled migration on SQLite."""

import pytest
from sqlalchemy import inspect, text

from app.database import Base, engine
from app.migrate import migrate

pytestmark = pytest.mark.skipif(
    engine.dialect.name != "sqlite", reason="exercises the SQLite rebuild path; PostgreSQL is covered separately"
)

OLD_COURSES = """
    CREATE TABLE courses (
        id INTEGER NOT NULL PRIMARY KEY,
        crn VARCHAR NOT NULL,
        course_code VARCHAR NOT NULL,
        title VARCHAR NOT NULL,
        instructor VARCHAR,
        time VARCHAR,
        days VARCHAR,
        schedule_type VARCHAR,
        term_code VARCHAR NOT NULL,
        term_name VARCHAR,
        section VARCHAR,
        {is_listed}
        seats_available INTEGER,
        seats_capacity INTEGER,
        seats_remaining INTEGER,
        last_checked DATETIME,
        created_at DATETIME,
        updated_at DATETIME
    )
"""


@pytest.fixture
def empty_db():
    Base.metadata.drop_all(bind=engine)
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS courses"))
    yield
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE IF EXISTS courses"))
    Base.metadata.drop_all(bind=engine)


def columns():
    return {c["name"] for c in inspect(engine).get_columns("courses")}


def seed(is_listed_column: bool):
    with engine.begin() as connection:
        connection.execute(text(OLD_COURSES.format(
            is_listed="is_listed BOOLEAN NOT NULL DEFAULT 1," if is_listed_column else ""
        )))
        connection.execute(text(
            "INSERT INTO courses (id, crn, course_code, title, term_code, seats_available, "
            "seats_capacity, seats_remaining) VALUES (1, '29046', 'ECE 30834', 'Graphics', "
            "'202720', 35, 120, 38)"
        ))


def read_seats():
    with engine.connect() as connection:
        return connection.execute(text(
            "SELECT seats_enrolled, seats_capacity, seats_remaining FROM courses WHERE id = 1"
        )).one()


def test_rename_in_place_keeps_the_data(empty_db):
    seed(is_listed_column=True)

    migrate()

    assert "seats_enrolled" in columns()
    assert "seats_available" not in columns()
    assert tuple(read_seats()) == (35, 120, 38)


def test_table_rebuild_carries_the_old_column_over(empty_db):
    """An older table without is_listed is rebuilt; the enrolled count must survive."""
    seed(is_listed_column=False)

    migrate()

    assert {"seats_enrolled", "is_listed", "section_gone_streak"} <= columns()
    assert "seats_available" not in columns()
    assert tuple(read_seats()) == (35, 120, 38)


def test_migrate_is_idempotent(empty_db):
    seed(is_listed_column=True)
    migrate()
    migrate()
    assert tuple(read_seats()) == (35, 120, 38)
