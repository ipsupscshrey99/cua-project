import os
import sys

# Ensure src directory is in sys.path for direct script execution
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from calculator import Calculator
from utils import format_currency, validate_email
from repositories.user_repository import UserRepository
from services.user_service import UserService


def run_demo():
    print("=== Calculator Demo ===")
    calc = Calculator()
    val1, val2 = 150.0, 50.0
    sum_result = calc.add(val1, val2)
    diff_result = calc.subtract(val1, val2)
    print(f"{val1} + {val2} = {sum_result}")
    print(f"{val1} - {val2} = {diff_result}")

    print("\n=== User Service & Repository Demo ===")
    user_repo = UserRepository()
    user_service = UserService(user_repository=user_repo)

    # Validate email helper demo
    email = "alice@example.com"
    if validate_email(email):
        print(f"Email '{email}' is valid.")

    # Create users
    user1 = user_service.create_user(name="Alice", email="alice@example.com", initial_balance=100.0)
    user2 = user_service.create_user(name="Bob", email="bob@example.com", initial_balance=250.0)

    print(f"Created User: {user1}")
    print(f"Created User: {user2}")

    # Deposit funds using Calculator and UserService
    deposit_amount = calc.multiply(25.0, 2)  # 50.0
    print(f"\nDepositing {format_currency(deposit_amount)} into Alice's account...")
    updated_user1 = user_service.deposit_funds(user1.user_id, deposit_amount)
    print(f"Updated Alice: {updated_user1}")

    # Display all users
    print("\n=== All Registered Users ===")
    for u in user_service.list_all_users():
        formatted_bal = format_currency(u.balance)
        print(f"ID: {u.user_id} | Name: {u.name} | Balance: {formatted_bal}")


if __name__ == "__main__":
    run_demo()
