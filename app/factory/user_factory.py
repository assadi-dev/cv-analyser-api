from app.models.user import User


class UserFactory:
    def __init__(self):
        pass

    @staticmethod
    def update_request_to_model(user: User, inputs: dict) -> User:
        """Updates an existing user model with input data."""
        for key, value in inputs.items():
            if hasattr(user, key):
                setattr(user, key, value)
        return user
