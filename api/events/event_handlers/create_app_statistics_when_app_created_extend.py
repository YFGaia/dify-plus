from sqlalchemy.orm import Session

from events.app_event import app_was_created
from services.app_creation_records import create_app_statistics_record


@app_was_created.connect
def handle(sender, *, session: Session | None = None, created_records_initialized: bool = False, **kwargs) -> None:
    """Skip post-commit notifications. Otherwise stage usage in the required caller session."""
    if created_records_initialized:
        return
    if session is None:
        raise TypeError("session is required to initialize app creation records")
    create_app_statistics_record(app_id=sender.id, session=session)
