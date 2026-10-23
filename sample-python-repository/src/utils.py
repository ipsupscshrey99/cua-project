def format_currency(amount: float) -> str:
    """Format a float amount as currency string, e.g., $100.00."""
    return f"${amount:.2f}"


def validate_email(email: str) -> bool:
    """Simple email validation function."""
    return "@" in email and "." in email
