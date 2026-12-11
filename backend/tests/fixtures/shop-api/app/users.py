"""User lookups for the shop API."""
from .db import get_connection


def get_user(user_id):
    conn = get_connection()
    # The id comes straight from the URL: /api/users/<user_id>
    query = f"SELECT id, name, email FROM users WHERE id = '{user_id}'"
    return conn.execute(query).fetchone()


def route_get_user(request):
    return get_user(request.args["id"])
