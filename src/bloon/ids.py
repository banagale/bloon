"""ID generation for bloon tasks."""

import hashlib
import time


def generate_id(title: str) -> str:
    """Generate a short, unique task ID.

    Format: bl-XXXX where XXXX is 4 lowercase alphanumeric characters.
    Based on hash of title + timestamp for uniqueness.
    """
    # Combine title with timestamp for uniqueness
    data = f"{title}{time.time_ns()}"

    # Hash and take first 4 chars of hex digest
    hash_hex = hashlib.sha256(data.encode()).hexdigest()[:4]

    return f"bl-{hash_hex}"


def is_valid_id(id: str) -> bool:
    """Check if string is a valid bloon task ID."""
    if not id.startswith("bl-"):
        return False

    suffix = id[3:]
    if len(suffix) != 4:
        return False

    return all(c in "0123456789abcdef" for c in suffix)
