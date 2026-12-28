import json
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


    @staticmethod
    def decrypt_request_to_user_model(inputs: str) -> User:
        json_data = json.loads(inputs)   
        return User(
            email=json_data.get("email"),
            first_name=json_data.get("first_name"),
            last_name=json_data.get("last_name"),
            password=json_data.get("password") or None,
            auth_provider=json_data.get("auth_provider") or None,
            professional_title=json_data.get("professional_title") or None,
            avatar_url=json_data.get("avatar_url") or None,
            email_verified=json_data.get("email_verified") or False
        )
