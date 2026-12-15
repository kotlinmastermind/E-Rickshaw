from typing import Optional, List
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from backend.infrastructure.database.session import get_db
from backend.api.deps import get_current_user
from backend.domain.models import User
from backend.application.services.support_chat_service import SupportChatService
from backend.application.services.tracking_advanced_service import TrackingAdvancedService
from backend.infrastructure.database.session import async_session_maker

router = APIRouter(prefix="/rides", tags=["Ride In-App Chat"])

async def _deliver_ride_chat_notification(notification_id: str) -> None:
    """Deliver one persisted chat alert without blocking the chat-message HTTP response."""
    from backend.application.services.notification_service import NotificationService

    async with async_session_maker() as session:
        try:
            await NotificationService(session).deliver_now(notification_id)
        except Exception:
            await session.rollback()
            import logging
            logging.getLogger(__name__).exception(
                "Ride chat push delivery failed for notification %s", notification_id
            )


class ChatMessagePayload(BaseModel):
    message_text: str = Field(..., json_schema_extra={"example": "I am waiting at the east foyer gate."})

class TranslateMessagePayload(BaseModel):
    text: str
    target_language: str = "hi"  # hi, mr, en

class MeetingPointPayload(BaseModel):
    point_name: str
    latitude: float
    longitude: float

@router.post("/{ride_id}/chat/messages")
async def send_ride_message(
    ride_id: str,
    payload: ChatMessagePayload,
    background_tasks: BackgroundTasks,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    msg = await SupportChatService.send_chat_message(
        session=db,
        ride_id=ride_id,
        sender_user_id=user.id,
        sender_role=user.role,
        message_text=payload.message_text
    )
    await db.commit()

    # Resolve the other participant only after the message is durably committed.
    # Push is persisted through the notification outbox; WebSocket delivery is
    # immediate and Redis Pub/Sub fans the event out across API workers.
    from backend.domain.models import Ride, CustomerProfile, DriverProfile
    from backend.application.services.notification_service import NotificationService
    from backend.api.routes.ws import ws_manager

    ride = await db.get(Ride, ride_id)
    recipient_user_id = None
    recipient_role = None
    if ride:
        customer = await db.get(CustomerProfile, ride.customer_id) if ride.customer_id else None
        driver = await db.get(DriverProfile, ride.assigned_driver_id) if ride.assigned_driver_id else None
        customer_user_id = customer.user_id if customer and customer.user_id else ride.customer_id
        driver_user_id = driver.user_id if driver and driver.user_id else ride.assigned_driver_id
        if user.id == customer_user_id:
            recipient_user_id, recipient_role = driver_user_id, "DRIVER"
        elif user.id == driver_user_id:
            recipient_user_id, recipient_role = customer_user_id, "CUSTOMER"

    event = {
        "event_type": "RIDE_CHAT_MESSAGE",
        "ride_id": ride_id,
        "message_id": msg.id,
        "sender_user_id": msg.sender_user_id,
        "sender_role": msg.sender_role,
        "message": msg.message,
        "message_text": msg.message,
        "sent_at": msg.sent_at.isoformat(),
    }
    await ws_manager.broadcast_ride_update(ride_id, event, include_admin=False)

    if recipient_user_id:
        try:
            notification = await NotificationService(db).create_notification(
                user_id=recipient_user_id,
                event_type="RIDE_CHAT_MESSAGE",
                title="New message from your " + ("driver" if msg.sender_role.upper() == "CUSTOMER" else "customer"),
                body="You have a new message in your active ride chat.",
                data={
                    "event_type": "RIDE_CHAT_MESSAGE",
                    "ride_id": ride_id,
                    "message_id": msg.id,
                    "route": "in_trip_chat",
                },
                dedupe_key=f"ride-chat:{msg.id}:{recipient_user_id}",
                action_url=f"/rides/{ride_id}/chat",
            )
            await db.commit()
            # Dispatch FCM after the response; the notification is already durable
            # and remains retryable if the provider is unavailable.
            background_tasks.add_task(_deliver_ride_chat_notification, notification.id)
        except Exception:
            await db.rollback()
            # Message delivery over WebSocket and persisted chat history remain valid;
            # notification failures are logged and must not roll back the sent message.
            import logging
            logging.getLogger(__name__).exception("Failed to queue ride chat notification for ride %s", ride_id)

    return {
        "status": "SENT",
        "message_id": msg.id,
        "chat_id": msg.chat_id,
        "sender_user_id": msg.sender_user_id,
        "sender_role": msg.sender_role,
        "message": msg.message,
        "message_text": msg.message,
        "sent_at": msg.sent_at.isoformat()
    }

@router.get("/{ride_id}/chat/messages")
async def get_ride_messages(
    ride_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    messages = await SupportChatService.get_chat_history(
        session=db,
        ride_id=ride_id,
        current_user_id=user.id
    )
    return [
        {
            "id": m.id,
            "sender_user_id": m.sender_user_id,
            "sender_role": m.sender_role,
            "message": m.message,
            "message_text": m.message,
            "translated_text": m.translated_text,
            "translated_language": m.translated_language,
            "meeting_point_name": m.meeting_point_name,
            "meeting_point_lat": m.meeting_point_lat,
            "meeting_point_lng": m.meeting_point_lng,
            "is_read": m.is_read,
            "sent_at": m.sent_at.isoformat()
        }
        for m in messages
    ]

# Feature 112: Suggested Quick-Reply Messages
@router.get("/{ride_id}/chat/quick-replies")
async def get_quick_replies(
    ride_id: str,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    service = TrackingAdvancedService(db)
    return service.get_quick_reply_templates(user.role)

# Feature 113: Message Translation
@router.post("/{ride_id}/chat/translate")
async def translate_chat_message(
    ride_id: str,
    payload: TranslateMessagePayload,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    service = TrackingAdvancedService(db)
    return await service.translate_message(payload.text, payload.target_language)

# Feature 114: Pickup Meeting-Point Chat
@router.post("/{ride_id}/chat/meeting-point")
async def send_meeting_point(
    ride_id: str,
    payload: MeetingPointPayload,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    service = TrackingAdvancedService(db)
    return await service.send_meeting_point_message(
        ride_id=ride_id,
        sender_user_id=user.id,
        sender_role=user.role,
        point_name=payload.point_name,
        lat=payload.latitude,
        lng=payload.longitude
    )
