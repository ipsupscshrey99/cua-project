from typing import List, Optional
try:
    from models.user import User
    from repositories.user_repository import UserRepository
except ImportError:
    from src.models.user import User
    from src.repositories.user_repository import UserRepository


class UserService:
    """Service layer for business logic related to users."""

    def __init__(self, user_repository: UserRepository):
        self.user_repository = user_repository
        self._next_id = 1

    def create_user(self, name: str, email: str, initial_balance: float = 0.0) -> User:
        """Create a new user and persist via the user repository."""
        user_id = self._next_id
        self._next_id += 1
        user = User(user_id=user_id, name=name, email=email, balance=initial_balance)
        return self.user_repository.save(user)

    def get_user_by_id(self, user_id: int) -> Optional[User]:
        """Retrieve a user by ID."""
        return self.user_repository.find_by_id(user_id)

    def deposit_funds(self, user_id: int, amount: float) -> User:
        """Deposit funds into a user's account."""
        user = self.get_user_by_id(user_id)
        if not user:
            raise ValueError(f"User with ID {user_id} not found.")
        user.deposit(amount)
        return self.user_repository.save(user)

    def list_all_users(self) -> List[User]:
        """Return all registered users."""
        return self.user_repository.find_all()
