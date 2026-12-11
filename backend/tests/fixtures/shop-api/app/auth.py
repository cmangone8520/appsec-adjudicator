def require_admin(fn):
    def wrapper(request):
        if not request.user or not request.user.is_admin:
            raise PermissionError("admins only")
        return fn(request)
    return wrapper
