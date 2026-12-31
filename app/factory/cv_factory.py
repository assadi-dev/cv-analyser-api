
from app.schemas.cv_upload import CVUploadResult
from app.models.cv import CV
from app.models.file import File
import uuid


class CVFactory:
    """
    CV factory — creates CV models from different input types.
    """
    @staticmethod
    def create_from_upload_result_to_model(user_id: str, input: CVUploadResult) -> CV:
        """
        Create a CV model from an upload result.
        """
        owner = uuid.UUID(user_id)
        return CV(
            user_id=owner,
            name=input.filename,
            is_default=False,
            extracted_text=input.extracted_text,
            file=File(
                user_id=owner,
                original_name=input.filename,
                size=input.size,
                mime_type=input.mime_type,
                extension=input.extension,
                key=input.key,
            ),
        )

    @staticmethod
    def update_request_to_model(cv: CV, inputs: dict) -> CV:
        """Updates an existing CV model with input data."""
        for key, value in inputs.items():
            if hasattr(cv, key):
                setattr(cv, key, value)
        return cv
