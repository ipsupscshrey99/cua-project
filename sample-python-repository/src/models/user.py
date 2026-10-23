class User:
    """Represents a User entity in the system."""

    def __init__(self, user_id: int, name: str, email: str, balance: float = 0.0):
        self.user_id = user_id
        self.name = name
        self.email = email
        self.balance = balance

    def deposit(self, amount: float) -> None:
        """Add funds to the user's balance."""
        if amount <= 0:
            raise ValueError("Deposit amount must be positive.")
        self.balance += amount

    def withdraw(self, amount: float) -> None:
        """Withdraw funds from the user's balance."""
        if amount <= 0:
            raise ValueError("Withdrawal amount must be positive.")
        if amount > self.balance:
            raise ValueError("Insufficient balance.")
        self.balance -= amount

    def to_dict(self) -> dict:
        """Convert the User instance to a dictionary representation."""
        return {
            "user_id": self.user_id,
            "name": self.name,
            "email": self.email,
            "balance": self.balance,
        }

    def __repr__(self) -> str:
        return f"User(id={self.user_id}, name='{self.name}', balance={self.balance})"
