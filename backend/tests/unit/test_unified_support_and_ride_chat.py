from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from backend.application.services.support_chat_service import SupportChatService
from backend.domain.models import (
    CustomerProfile,
    DriverProfile,
    FareRule,
    Ride,
    SupportMessage,
    User,
    VehicleCategory,
)


def _phone() -> str:
    return "+91" + str(7000000000 + (uuid.uuid4().int % 999999999))


@pytest.mark.asyncio
async def test_driver_helpdesk_uses_shared_admin_reply_thread_and_hides_internal_notes(db_session):
    driver = User(
        phone_number=_phone(),
        full_name="Support Test Driver",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    other_driver = User(
        phone_number=_phone(),
        full_name="Other Support Driver",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    admin = User(
        phone_number=_phone(),
        full_name="Support Desk Admin",
        role="admin",
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([driver, other_driver, admin])
    await db_session.flush()

    ticket = await SupportChatService.create_ticket(
        session=db_session,
        user_id=driver.id,
        subject="Driver app support",
        category="DRIVER_SUPPORT",
        description="The driver's duty screen needs assistance.",
    )
    await db_session.flush()

    driver_view = await SupportChatService.get_ticket_with_messages(
        session=db_session,
        ticket_id=ticket.id,
        current_user_id=driver.id,
        is_staff=False,
    )
    assert driver_view["user_role"] == "DRIVER"
    assert driver_view["messages"][0]["sender_role"] == "DRIVER"

    await SupportChatService.post_ticket_message(
        session=db_session,
        ticket_id=ticket.id,
        sender_user_id=admin.id,
        message_text="The issue is being reviewed by the support desk.",
        is_staff=True,
    )
    await SupportChatService.post_ticket_message(
        session=db_session,
        ticket_id=ticket.id,
        sender_user_id=admin.id,
        message_text="Internal handover note for the next support agent.",
        is_internal_only=True,
        is_staff=True,
    )
    await db_session.flush()

    driver_view = await SupportChatService.get_ticket_with_messages(
        session=db_session,
        ticket_id=ticket.id,
        current_user_id=driver.id,
        is_staff=False,
    )
    assert [message["sender_role"] for message in driver_view["messages"]] == ["DRIVER", "ADMIN"]
    assert all(not message["is_internal_only"] for message in driver_view["messages"])

    admin_view = await SupportChatService.get_ticket_with_messages(
        session=db_session,
        ticket_id=ticket.id,
        current_user_id=admin.id,
        is_staff=True,
    )
    assert [message["sender_role"] for message in admin_view["messages"]] == ["DRIVER", "ADMIN", "ADMIN"]
    assert admin_view["messages"][-1]["is_internal_only"] is True

    with pytest.raises(HTTPException) as denied:
        await SupportChatService.get_ticket_with_messages(
            session=db_session,
            ticket_id=ticket.id,
            current_user_id=other_driver.id,
            is_staff=False,
        )
    assert denied.value.status_code == 403


@pytest.mark.asyncio
async def test_ride_chat_is_unavailable_before_acceptance_and_shared_after_assignment(db_session):
    customer = User(
        phone_number=_phone(),
        full_name="Ride Chat Customer",
        role="customer",
        is_active=True,
        is_verified=True,
    )
    driver = User(
        phone_number=_phone(),
        full_name="Ride Chat Driver",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    outsider = User(
        phone_number=_phone(),
        full_name="Unrelated Driver",
        role="driver",
        is_active=True,
        is_verified=True,
    )
    admin = User(
        phone_number=_phone(),
        full_name="Support Administrator",
        role="admin",
        is_active=True,
        is_verified=True,
    )
    db_session.add_all([customer, driver, outsider, admin])
    await db_session.flush()

    customer_profile = CustomerProfile(user_id=customer.id)
    driver_profile = DriverProfile(user_id=driver.id, license_number="CHAT-" + uuid.uuid4().hex[:12].upper())
    db_session.add_all([customer_profile, driver_profile])
    await db_session.flush()

    category = (await db_session.execute(select(VehicleCategory).limit(1))).scalars().first()
    assert category is not None
    fare_rule = (
        await db_session.execute(
            select(FareRule).where(FareRule.category_id == category.id).limit(1)
        )
    ).scalars().first()
    assert fare_rule is not None

    ride = Ride(
        customer_id=customer_profile.id,
        assigned_driver_id=driver_profile.id,
        vehicle_category_id=category.id,
        fare_rule_id=fare_rule.id,
        status="REQUESTED",
        pickup_address="Patna Junction",
        pickup_latitude=25.6093,
        pickup_longitude=85.1376,
        destination_address="AIIMS Patna",
        destination_latitude=25.5615,
        destination_longitude=85.0441,
        start_otp="123456",
        estimated_distance_km=4.8,
        estimated_duration_minutes=18.0,
        estimated_fare_cents=4500,
    )
    db_session.add(ride)
    await db_session.flush()

    with pytest.raises(HTTPException) as customer_too_early:
        await SupportChatService.send_chat_message(
            session=db_session,
            ride_id=ride.id,
            sender_user_id=customer.id,
            sender_role="CUSTOMER",
            message_text="Is the driver assigned?",
        )
    assert customer_too_early.value.status_code == 409

    with pytest.raises(HTTPException) as driver_too_early:
        await SupportChatService.get_chat_history(
            session=db_session,
            ride_id=ride.id,
            current_user_id=driver.id,
        )
    assert driver_too_early.value.status_code == 409

    ride.status = "ASSIGNED"
    await db_session.flush()

    await SupportChatService.send_chat_message(
        session=db_session,
        ride_id=ride.id,
        sender_user_id=driver.id,
        sender_role="DRIVER",
        message_text="I have accepted your ride.",
    )
    await SupportChatService.send_chat_message(
        session=db_session,
        ride_id=ride.id,
        sender_user_id=customer.id,
        sender_role="CUSTOMER",
        message_text="I am at the main gate.",
    )

    customer_history = await SupportChatService.get_chat_history(
        session=db_session,
        ride_id=ride.id,
        current_user_id=customer.id,
    )
    driver_history = await SupportChatService.get_chat_history(
        session=db_session,
        ride_id=ride.id,
        current_user_id=driver.id,
    )
    assert [message.sender_role for message in customer_history] == ["DRIVER", "CUSTOMER"]
    assert [message.message for message in driver_history] == [
        "I have accepted your ride.",
        "I am at the main gate.",
    ]

    with pytest.raises(HTTPException) as outsider_denied:
        await SupportChatService.get_chat_history(
            session=db_session,
            ride_id=ride.id,
            current_user_id=outsider.id,
        )
    assert outsider_denied.value.status_code == 403

    with pytest.raises(HTTPException) as admin_denied:
        await SupportChatService.get_chat_history(
            session=db_session,
            ride_id=ride.id,
            current_user_id=admin.id,
        )
    assert admin_denied.value.status_code == 403

    ride.status = "COMPLETED"
    await db_session.flush()
    with pytest.raises(HTTPException) as closed_chat:
        await SupportChatService.send_chat_message(
            session=db_session,
            ride_id=ride.id,
            sender_user_id=customer.id,
            sender_role="CUSTOMER",
            message_text="Can you still see this?",
        )
    assert closed_chat.value.status_code == 409


def test_support_inbox_routes_require_the_support_permission():
    from backend.api.deps import _ADMIN_PERMISSION_PATHS

    required_routes = {
        ("GET", "/admin/support/tickets"),
        ("GET", "/admin/support/tickets/{ticket_id}"),
        ("POST", "/admin/support/tickets/{ticket_id}/messages"),
        ("POST", "/admin/support/tickets/{ticket_id}/read"),
        ("POST", "/admin/support/legacy-driver-tickets/{ticket_id}/reply"),
        ("PUT", "/admin/support/tickets/{ticket_id}/status"),
    }
    for route in required_routes:
        assert _ADMIN_PERMISSION_PATHS.get(route) == "admin.support.manage"
