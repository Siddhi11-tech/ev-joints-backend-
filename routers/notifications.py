import os

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from db.models.device import UserDevice
from db.models.user import User
from db.session import get_db
from models import PushNotificationRequest

router = APIRouter(tags=["notifications"])

_fcm_app = None


def _get_fcm_app():
    global _fcm_app
    if _fcm_app is not None:
        return _fcm_app
    project_id   = os.getenv("FCM_PROJECT_ID", "")
    client_email = os.getenv("FCM_CLIENT_EMAIL", "")
    private_key  = os.getenv("FCM_PRIVATE_KEY", "").replace("\\n", "\n")
    if not all([project_id, client_email, private_key]):
        return None
    try:
        import firebase_admin
        from firebase_admin import credentials
        cred = credentials.Certificate({
            "type": "service_account",
            "project_id": project_id,
            "private_key": private_key,
            "client_email": client_email,
            "token_uri": "https://oauth2.googleapis.com/token",
        })
        _fcm_app = firebase_admin.initialize_app(cred)
        return _fcm_app
    except Exception:
        return None


@router.post("/send")
async def send_push_notification(
    body: PushNotificationRequest,
    db: AsyncSession = Depends(get_db),
):
    # Resolve integer user.id from UUID user_id
    int_user_id = await db.scalar(
        select(User.id).where(User.user_id == body.user_id)
    )
    if int_user_id is None:
        raise HTTPException(404, f"User {body.user_id!r} not found")

    # Fetch active FCM tokens for this user
    result = await db.execute(
        select(UserDevice.fcm_token).where(
            UserDevice.user_id == int_user_id,
            UserDevice.is_active == True,
            UserDevice.fcm_token.isnot(None),
        )
    )
    tokens = [row[0] for row in result.all() if row[0]]

    if not tokens:
        return {"success": False, "message_id": None, "detail": "No active FCM tokens for user"}

    app = _get_fcm_app()
    if not app:
        return {"success": False, "message_id": None, "detail": "FCM credentials not configured"}

    from firebase_admin import messaging
    sent_ids = []
    for token in tokens:
        try:
            msg = messaging.Message(
                notification=messaging.Notification(title=body.title, body=body.body),
                data=body.data or {},
                token=token,
            )
            message_id = messaging.send(msg, app=app)
            sent_ids.append(message_id)
        except Exception:
            continue

    return {"success": bool(sent_ids), "message_id": sent_ids[0] if sent_ids else None}
