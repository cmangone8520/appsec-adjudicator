"""Product search."""
from .db import get_connection


def search_products(term):
    conn = get_connection()
    # Parameterized: the driver escapes the term.
    return conn.execute("SELECT id, name FROM products WHERE name LIKE ?", (f"%{term}%",)).fetchall()


def route_search(request):
    return search_products(request.args.get("q", ""))
