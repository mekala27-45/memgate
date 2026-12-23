"""Keys for aggregate reports, where an absent scope has a legacy label."""


def scope_key(scope: str | None, *, missing: str = "default") -> str:
    """Keep names exact and reserve the fallback for rows without a scope.

    Escaping the prefix itself keeps the mapping one-to-one, including when
    a caller has already named a scope "name:default". Never use these keys
    to enforce policy or change the raw labels in a store.
    """
    if scope is None:
        return missing
    if not isinstance(scope, str) or not scope.strip():
        raise ValueError("scope must be a nonblank string or None")
    if scope == missing or scope.startswith("name:"):
        return "name:" + scope
    return scope
