from typing import Dict, List, Optional
try:
    from models.user import User
except ImportError:
    from src.models.user import User


class UserRepository:
    """In-memory repository for managing User entities."""

    def __init__(self):
        self._users: Dict[int, User] = {}

    def save(self, user: User) -> User:
        """Save or update a user in the repository."""
        self._users[user.user_id] = user
        return user

    def find_by_id(self, user_id: int) -> Optional[User]:
        """Find a user by their user ID. Returns None if not found."""
        return self._users.get(user_id)

    def find_all(self) -> List[User]:
        """Return a list of all users."""
        return list(self._users.values())

    def delete(self, user_id: int) -> bool:
        """Delete a user by ID. Returns True if deleted, False if not found."""
        if user_id in self._users:
            del self._users[user_id]
            return True
        return False
