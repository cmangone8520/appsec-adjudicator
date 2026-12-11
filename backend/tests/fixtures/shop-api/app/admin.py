"""Admin tools."""
from .auth import require_admin


@require_admin
def render_banner(request):
    # Admins can set an HTML banner shown to all users.
    message = request.form["banner"]
    return "<div class='banner'>" + message + "</div>"
