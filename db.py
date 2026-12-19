"""
Thin data-access layer over the Neon Postgres database.
Uses psycopg2 (sync) run via asyncio.to_thread so it plays nicely with the
async bot handlers without needing a separate async driver.
"""
import os
import asyncio
import psycopg2
from psycopg2.extras import RealDictCursor

DATABASE_URL = os.environ.get("DATABASE_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL environment variable is not set (your Neon connection string).")


def _connect():
    return psycopg2.connect(DATABASE_URL, cursor_factory=RealDictCursor)


def _add_entry_sync(label, username_enc, password_enc, followers, following, posts, verified, photo_file_id):
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO vault_entries
                    (label, username_enc, password_enc, followers, following, posts, verified, photo_file_id)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (label, username_enc, password_enc, followers, following, posts, verified, photo_file_id),
            )
            return cur.fetchone()["id"]


def _list_entries_sync():
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, label FROM vault_entries ORDER BY label ASC")
            return cur.fetchall()


def _get_entry_sync(entry_id):
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM vault_entries WHERE id = %s", (entry_id,))
            return cur.fetchone()


def _search_entries_sync(query):
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, label FROM vault_entries WHERE label ILIKE %s ORDER BY label ASC",
                (f"%{query}%",),
            )
            return cur.fetchall()


def _delete_entry_sync(entry_id):
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM vault_entries WHERE id = %s", (entry_id,))


def _update_entry_sync(entry_id, field, value):
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(f"UPDATE vault_entries SET {field} = %s WHERE id = %s", (value, entry_id))


def _all_entries_full_sync():
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM vault_entries ORDER BY label ASC")
            return cur.fetchall()


def _stats_sync():
    with _connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT COUNT(*) AS total,
                       COUNT(*) FILTER (WHERE verified) AS verified,
                       COUNT(photo_file_id) AS with_photo
                FROM vault_entries
                """
            )
            return cur.fetchone()


# Public async-friendly wrappers

async def add_entry(*args):
    return await asyncio.to_thread(_add_entry_sync, *args)


async def list_entries():
    return await asyncio.to_thread(_list_entries_sync)


async def get_entry(entry_id):
    return await asyncio.to_thread(_get_entry_sync, entry_id)


async def search_entries(query):
    return await asyncio.to_thread(_search_entries_sync, query)


async def delete_entry(entry_id):
    return await asyncio.to_thread(_delete_entry_sync, entry_id)


async def update_entry(entry_id, field, value):
    # field is only ever one of a small fixed whitelist — see bot.py — never user-supplied raw SQL
    return await asyncio.to_thread(_update_entry_sync, entry_id, field, value)


async def all_entries_full():
    return await asyncio.to_thread(_all_entries_full_sync)


async def stats():
    return await asyncio.to_thread(_stats_sync)
