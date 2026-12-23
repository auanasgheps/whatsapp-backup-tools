"""System events and message association definitions and formatters.

Exhaustively maps WhatsApp system message action types, event types, and
association types across Android and iOS platforms.
"""

from enum import IntEnum


class SystemActionType(IntEnum):
    """Android message_system action_type constants."""

    SUBJECT_CHANGE = 1
    PARTICIPANT_JOINED_LEGACY = 4
    PARTICIPANT_LEFT_LEGACY = 5
    ICON_CHANGED = 6
    ICON_DELETED = 7
    GROUP_CREATED = 11
    PARTICIPANT_ADDED = 12
    PARTICIPANT_LEFT = 13
    PARTICIPANT_REMOVED = 14
    ADMIN_PROMOTED = 15
    E2E_ENCRYPTION = 18
    EPHEMERAL_TOGGLE = 19
    ADMIN_DEMOTED = 20
    DESCRIPTION_CHANGED = 27
    DESCRIPTION_DELETED = 28
    EPHEMERAL_SETTING = 56
    ANNOUNCEMENT_MODE = 58
    BIZ_ACCOUNT_STATE = 61
    INITIAL_PRIVACY_PROVIDER = 67
    EPHEMERAL_TIMER_SET = 67
    EPHEMERAL_SETTING_ALT = 68
    BIZ_ACCOUNT_VERIFIED = 69
    LINKED_GROUP_CALL = 70
    JOINED_VIA_INVITE_LINK = 79
    JOINED_VIA_INVITE_LINK_ALT = 123
    MEMBERSHIP_APPROVAL_REQUEST = 124
    COMMUNITY_LINK_CHANGED = 127
    E2E_IDENTITY_NOTICE = 129
    MEMBERSHIP_APPROVAL_MODE = 136
    MEMBERSHIP_APPROVAL_APPROVED = 144
    EPHEMERAL_DEFAULT_TIMER = 146


ALLOWED_GROUP_SYSTEM_ACTIONS = (
    int(SystemActionType.SUBJECT_CHANGE),
    int(SystemActionType.PARTICIPANT_JOINED_LEGACY),
    int(SystemActionType.PARTICIPANT_LEFT_LEGACY),
    int(SystemActionType.ICON_CHANGED),
    int(SystemActionType.ICON_DELETED),
    int(SystemActionType.GROUP_CREATED),
    int(SystemActionType.PARTICIPANT_ADDED),
    int(SystemActionType.PARTICIPANT_LEFT),
    int(SystemActionType.PARTICIPANT_REMOVED),
    int(SystemActionType.ADMIN_PROMOTED),
    int(SystemActionType.EPHEMERAL_TOGGLE),
    int(SystemActionType.ADMIN_DEMOTED),
    int(SystemActionType.DESCRIPTION_CHANGED),
    int(SystemActionType.DESCRIPTION_DELETED),
    int(SystemActionType.EPHEMERAL_SETTING),
    int(SystemActionType.ANNOUNCEMENT_MODE),
    int(SystemActionType.EPHEMERAL_SETTING_ALT),
    int(SystemActionType.LINKED_GROUP_CALL),
    int(SystemActionType.JOINED_VIA_INVITE_LINK),
    int(SystemActionType.JOINED_VIA_INVITE_LINK_ALT),
    int(SystemActionType.MEMBERSHIP_APPROVAL_REQUEST),
    int(SystemActionType.COMMUNITY_LINK_CHANGED),
    int(SystemActionType.MEMBERSHIP_APPROVAL_MODE),
    int(SystemActionType.MEMBERSHIP_APPROVAL_APPROVED),
    int(SystemActionType.EPHEMERAL_DEFAULT_TIMER),
)


class IOSEventType(IntEnum):
    """iOS ZGROUPEVENTTYPE constants."""

    NONE = 0
    SUBJECT_CHANGED = 1
    PARTICIPANT_JOINED_OR_ADDED = 2
    ICON_CHANGED = 3
    PARTICIPANT_LEFT = 4
    ADMIN_DEMOTED = 5
    NUMBER_CHANGED = 6
    PARTICIPANT_REMOVED = 7
    ADMIN_PROMOTED = 9
    DESCRIPTION_CHANGED = 10
    GROUP_CREATED = 12
    JOINED_VIA_INVITE_LINK = 15
    CONTACT_SHARED = 21
    DISAPPEARING_MESSAGES = 26
    SETTINGS_CHANGED_36 = 36
    SETTINGS_CHANGED_37 = 37
    APPROVAL_CHANGE = 38
    MEMBERSHIP_APPROVAL_ADDED = 44
    MULTIPLE_PARTICIPANTS_ADDED = 50
    SECURITY_CODE_CHANGED = 56
    ANNOUNCEMENT_MODE = 58


class AssociationType(IntEnum):
    """Message association types across Android and iOS."""

    # Android (message_association)
    ANDROID_REPLY_OR_ALBUM = 1
    ANDROID_BOT_THREAD = 2
    ANDROID_STATUS_REPLY = 3
    ANDROID_HD_VIDEO = 7
    ANDROID_MOTION_PHOTO = 11
    ANDROID_HD_PHOTO = 12
    ANDROID_ALBUM_PARENT = 13

    # iOS (ExtChatDatabase message_parent_association)
    IOS_ALBUM_ITEM = 1
    IOS_HD_VIDEO = 5
    IOS_HD_PHOTO = 10
    IOS_LIVE_PHOTO = 12


def format_participant_names(names: list[str]) -> str:
    """Format a list of participant names, capping after 3 with an overflow count."""
    if not names:
        return "Someone"
    if len(names) == 1:
        return names[0]
    if len(names) == 2:
        return f"{names[0]} and {names[1]}"
    if len(names) == 3:
        return f"{names[0]}, {names[1]}, and {names[2]}"
    overflow = len(names) - 3
    suffix = "other" if overflow == 1 else "others"
    return f"{names[0]}, {names[1]}, {names[2]}, and {overflow} {suffix}"


def _tok(val: str) -> str:
    """Convert internal English placeholder sentinels into i18n marker tokens."""
    low = val.strip().lower()
    if low == "you":
        return "__YOU__"
    if low == "someone":
        return "__SOMEONE__"
    if low == "a contact":
        return "__A_CONTACT__"
    if low == "this contact":
        return "__THIS_CONTACT__"
    if low == "a participant":
        return "__A_PARTICIPANT__"
    return val


_IDENTITY_PARAM_KEYS = frozenset({"actor", "target", "old_name", "new_name", "contact"})


def _ev(key: str, fallback: str, **params: object) -> tuple[str, dict]:
    clean_params = {
        k: (_tok(v) if k in _IDENTITY_PARAM_KEYS and isinstance(v, str) else v)
        for k, v in params.items()
    }
    return fallback, {"key": key, "params": clean_params}


def _format_disappearing_event(secs: int) -> tuple[str, dict]:
    """Format a disappearing-message timer event with proper singular/plural units."""
    if secs <= 0:
        return _ev("system.disappearing_off", "Disappearing messages turned off")
    days = secs // 86400
    if days >= 1:
        unit = "day" if days == 1 else "days"
        return _ev(
            "system.disappearing_days",
            f"Disappearing messages set to {days} {unit}",
            count=days,
            plural=(days != 1),
        )
    hours = secs // 3600
    if hours >= 1:
        unit = "hour" if hours == 1 else "hours"
        return _ev(
            "system.disappearing_hours",
            f"Disappearing messages set to {hours} {unit}",
            count=hours,
            plural=(hours != 1),
        )
    minutes = max(1, secs // 60)
    unit = "minute" if minutes == 1 else "minutes"
    return _ev(
        "system.disappearing_hours",
        f"Disappearing messages set to {minutes} {unit}",
        count=minutes,
        plural=(minutes != 1),
    )


def _format_disappearing_default_event(secs: int) -> tuple[str, dict]:
    """Format a default disappearing-message timer event with proper singular/plural units."""
    if secs <= 0:
        return _ev("system.disappearing_off", "Disappearing messages turned off")
    days = secs // 86400
    if days >= 1:
        unit = "day" if days == 1 else "days"
        return _ev(
            "system.disappearing_default_days",
            f"New messages in this chat will disappear after {days} {unit}",
            count=days,
            plural=(days != 1),
        )
    return _format_disappearing_event(secs)


def format_android_system_event(
    action_type: int | None,
    actor: str,
    targets: list[str],
    text: str,
    metadata: dict[str, str],
) -> str:
    """Format an Android service event into human-readable text."""
    return build_android_system_event(action_type, actor, targets, text, metadata)[0]


def build_android_system_event(
    action_type: int | None,
    actor: str,
    targets: list[str],
    text: str,
    metadata: dict[str, str],
) -> tuple[str, dict | None]:
    """Build an Android service event returning (english_text, i18n_descriptor)."""
    target_str = format_participant_names(targets) if targets else "Someone"

    # Number change
    if "new_phone" in metadata and metadata["new_phone"]:
        old_name = metadata.get("old_phone", actor or "A contact")
        new_name = metadata["new_phone"]
        return _ev(
            "system.number_changed",
            f"{old_name} changed their phone number to {new_name}.",
            old_name=old_name,
            new_name=new_name,
        )

    # Security code change
    if metadata.get("is_device_change"):
        contact_name = target_str if target_str != "Someone" else (actor or "this contact")
        return _ev(
            "system.security_code_changed",
            f"Your security code with {contact_name} changed.",
            contact=contact_name,
        )

    if action_type == SystemActionType.SUBJECT_CHANGE:
        if text:
            return _ev(
                "system.subject_changed_to",
                f'{actor} changed the subject to "{text}"',
                actor=actor,
                text=text,
            )
        return _ev("system.subject_changed", f"{actor} changed the group subject", actor=actor)

    if action_type in (
        SystemActionType.PARTICIPANT_ADDED,
        SystemActionType.PARTICIPANT_JOINED_LEGACY,
    ):
        if target_str in ("You", "you") and (not actor or actor in ("Someone", "You")):
            return _ev("system.you_joined", "You joined")
        if actor and actor != "Someone" and actor != target_str:
            return _ev(
                "system.actor_added_target",
                f"{actor} added {target_str}",
                actor=actor,
                target=target_str,
            )
        return _ev("system.target_joined", f"{target_str} joined", target=target_str)

    if action_type in (
        SystemActionType.JOINED_VIA_INVITE_LINK,
        SystemActionType.JOINED_VIA_INVITE_LINK_ALT,
    ):
        if target_str in ("You", "you"):
            return _ev(
                "system.you_joined_link",
                "You joined using this group's invite link",
            )
        return _ev(
            "system.target_joined_link",
            f"{target_str} joined using this group's invite link",
            target=target_str,
        )

    if action_type in (
        SystemActionType.PARTICIPANT_LEFT,
        SystemActionType.PARTICIPANT_LEFT_LEGACY,
    ):
        if target_str in ("You", "you"):
            return _ev("system.you_left", "You left")
        return _ev("system.target_left", f"{target_str} left", target=target_str)

    if action_type == SystemActionType.PARTICIPANT_REMOVED:
        if target_str in ("You", "you"):
            if actor and actor not in ("Someone", "You"):
                return _ev("system.actor_removed_you", f"{actor} removed you", actor=actor)
            return _ev("system.you_were_removed", "You were removed")
        if actor and actor != "Someone" and actor != target_str:
            return _ev(
                "system.actor_removed_target",
                f"{actor} removed {target_str}",
                actor=actor,
                target=target_str,
            )
        return _ev("system.target_was_removed", f"{target_str} was removed", target=target_str)

    if action_type == SystemActionType.GROUP_CREATED:
        if text:
            return _ev(
                "system.group_created_named",
                f'{actor} created group "{text}"',
                actor=actor,
                text=text,
            )
        return _ev("system.group_created", f"{actor} created this group", actor=actor)

    if action_type == SystemActionType.ICON_CHANGED:
        return _ev("system.icon_changed", f"{actor} changed this group's icon", actor=actor)

    if action_type == SystemActionType.ICON_DELETED:
        return _ev("system.icon_deleted", f"{actor} deleted this group's icon", actor=actor)

    if action_type == SystemActionType.DESCRIPTION_CHANGED:
        return _ev("system.desc_changed", f"{actor} changed the group description", actor=actor)

    if action_type == SystemActionType.DESCRIPTION_DELETED:
        return _ev("system.desc_deleted", f"{actor} deleted the group description", actor=actor)

    if action_type == SystemActionType.ADMIN_PROMOTED:
        if target_str in ("You", "you"):
            return _ev("system.admin_promoted_you", "You're now an admin")
        return _ev(
            "system.admin_promoted_other", f"{target_str} is now an admin", target=target_str
        )

    if action_type == SystemActionType.ADMIN_DEMOTED:
        if target_str in ("You", "you"):
            return _ev("system.admin_demoted_you", "You're no longer an admin")
        return _ev(
            "system.admin_demoted_other", f"{target_str} is no longer an admin", target=target_str
        )

    if action_type in (
        SystemActionType.E2E_ENCRYPTION,
        SystemActionType.E2E_IDENTITY_NOTICE,
    ):
        biz_name = metadata.get("verified_biz_name")
        if biz_name:
            return _ev(
                "system.e2e_biz",
                f"This chat is with the official business account of {biz_name}. Messages and calls are end-to-end encrypted.",
                biz_name=biz_name,
            )
        return _ev(
            "system.e2e_notice",
            "Messages and calls are end-to-end encrypted. No one outside of this chat, not even WhatsApp, can read or listen to them.",
        )

    if action_type == SystemActionType.INITIAL_PRIVACY_PROVIDER:
        if text and text.isdigit():
            return _format_disappearing_event(int(text))
        biz_name = metadata.get("verified_biz_name")
        if biz_name:
            return _ev(
                "system.e2e_biz",
                f"This chat is with the official business account of {biz_name}. Messages and calls are end-to-end encrypted.",
                biz_name=biz_name,
            )
        return _ev(
            "system.e2e_notice",
            "Messages and calls are end-to-end encrypted. No one outside of this chat, not even WhatsApp, can read or listen to them.",
        )

    if action_type in (
        SystemActionType.EPHEMERAL_TOGGLE,
        SystemActionType.EPHEMERAL_SETTING,
        SystemActionType.EPHEMERAL_SETTING_ALT,
    ):
        dur = metadata.get("setting_duration") or metadata.get("duration") or text
        secs = int(dur) if dur and str(dur).isdigit() else 0
        return _format_disappearing_event(secs)

    if action_type == SystemActionType.LINKED_GROUP_CALL:
        return _ev("system.linked_group_call", "Group call")

    if action_type == SystemActionType.EPHEMERAL_DEFAULT_TIMER:
        secs = int(text) if text and text.isdigit() else 0
        return _format_disappearing_default_event(secs)

    if action_type == SystemActionType.ANNOUNCEMENT_MODE:
        if (text or "").lower() == "true":
            return _ev(
                "system.announcement_admins_only",
                "Only admins can send messages in this group",
            )
        return _ev(
            "system.announcement_all",
            "All participants can send messages in this group",
        )

    if action_type in (SystemActionType.BIZ_ACCOUNT_STATE, SystemActionType.BIZ_ACCOUNT_VERIFIED):
        if str(metadata.get("privacy_message_type")) == "1":
            return _ev(
                "system.e2e_notice",
                "Messages and calls are end-to-end encrypted. No one outside of this chat, not even WhatsApp, can read or listen to them.",
            )
        return _ev("system.biz_account", "This chat is now with a WhatsApp Business account.")

    if action_type in (
        SystemActionType.MEMBERSHIP_APPROVAL_REQUEST,
        SystemActionType.MEMBERSHIP_APPROVAL_APPROVED,
    ):
        if actor and actor != "Someone" and actor != target_str:
            return _ev(
                "system.approval_approved",
                f"{actor} approved {target_str}'s request to join",
                actor=actor,
                target=target_str,
            )
        return _ev(
            "system.approval_joined",
            f"{target_str} joined after admin approval",
            target=target_str,
        )

    if action_type == SystemActionType.COMMUNITY_LINK_CHANGED:
        parent_name = metadata.get("community_name", "")
        if parent_name:
            return _ev(
                "system.community_added_named",
                f'{actor} added this group to community "{parent_name}"',
                actor=actor,
                parent_name=parent_name,
            )
        return _ev(
            "system.community_added",
            f"{actor} added this group to the community",
            actor=actor,
        )

    if action_type == SystemActionType.MEMBERSHIP_APPROVAL_MODE:
        if (text or "").lower() == "true":
            return _ev(
                "system.approval_required",
                "Admin approval is required to join this group",
            )
        return _ev(
            "system.approval_not_required",
            "Admin approval is no longer required to join this group",
        )

    if (
        text
        and not text.startswith("{")
        and "@lid" not in text
        and text.lower() not in ("true", "false")
        and not text.isdigit()
    ):
        return text, None

    return _ev("system.group_event", "Group event")


def format_ios_system_event(
    event_type: int | None,
    actor: str,
    targets: list[str],
    text: str,
    is_from_me: bool,
) -> str:
    """Format an iOS service event into human-readable text."""
    return build_ios_system_event(event_type, actor, targets, text, is_from_me)[0]


def build_ios_system_event(
    event_type: int | None,
    actor: str,
    targets: list[str],
    text: str,
    is_from_me: bool,
) -> tuple[str, dict | None]:
    """Build an iOS service event returning (english_text, i18n_descriptor)."""
    target_str = format_participant_names(targets) if targets else "Someone"

    if event_type == IOSEventType.NUMBER_CHANGED:
        new_phone = text if text and not text.startswith("{") else ""
        if new_phone:
            old_name = actor if actor and actor != "Someone" else "A contact"
            return _ev(
                "system.number_changed",
                f"{old_name} changed their phone number to {new_phone}.",
                old_name=old_name,
                new_name=new_phone,
            )
        return _ev("system.number_changed_generic", "Phone number changed")

    if event_type == IOSEventType.SECURITY_CODE_CHANGED:
        contact_name = actor if actor and actor != "Someone" else target_str
        return _ev(
            "system.security_code_changed",
            f"Your security code with {contact_name} changed.",
            contact=contact_name,
        )

    if event_type == IOSEventType.GROUP_CREATED:
        if text:
            return _ev(
                "system.group_created_named",
                f'{actor} created group "{text}"',
                actor=actor,
                text=text,
            )
        return _ev("system.group_created", f"{actor} created this group", actor=actor)

    if event_type == IOSEventType.SUBJECT_CHANGED:
        if text:
            return _ev(
                "system.subject_changed_to",
                f'{actor} changed the subject to "{text}"',
                actor=actor,
                text=text,
            )
        return _ev("system.subject_changed", f"{actor} changed the group subject", actor=actor)

    if event_type == IOSEventType.ICON_CHANGED:
        if text == "deleted":
            return _ev("system.icon_deleted", f"{actor} deleted this group's icon", actor=actor)
        return _ev("system.icon_changed", f"{actor} changed this group's icon", actor=actor)

    if event_type == IOSEventType.PARTICIPANT_LEFT:
        if is_from_me or target_str in ("You", "you"):
            return _ev("system.you_left", "You left")
        return _ev("system.target_left", f"{target_str} left", target=target_str)

    if event_type == IOSEventType.JOINED_VIA_INVITE_LINK:
        if is_from_me or target_str in ("You", "you"):
            return _ev("system.you_joined_link", "You joined using this group's invite link")
        return _ev(
            "system.target_joined_link",
            f"{target_str} joined using this group's invite link",
            target=target_str,
        )

    if event_type in (
        IOSEventType.PARTICIPANT_JOINED_OR_ADDED,
        IOSEventType.MULTIPLE_PARTICIPANTS_ADDED,
        IOSEventType.MEMBERSHIP_APPROVAL_ADDED,
    ):
        if target_str in ("You", "you"):
            if actor and actor != "Someone" and actor != "You":
                return _ev("system.actor_added_you", f"{actor} added you", actor=actor)
            return _ev("system.you_joined", "You joined")
        if actor == "You":
            return _ev("system.you_added_target", f"You added {target_str}", target=target_str)
        if actor and actor != "Someone" and actor != target_str:
            return _ev(
                "system.actor_added_target",
                f"{actor} added {target_str}",
                actor=actor,
                target=target_str,
            )
        return _ev("system.target_joined", f"{target_str} joined", target=target_str)

    if event_type == IOSEventType.PARTICIPANT_REMOVED:
        if target_str in ("You", "you"):
            if actor and actor != "Someone" and actor != "You":
                return _ev("system.actor_removed_you", f"{actor} removed you", actor=actor)
            return _ev("system.you_left", "You left")
        if actor == "You":
            return _ev("system.you_removed_target", f"You removed {target_str}", target=target_str)
        if actor and actor != "Someone" and actor != target_str:
            return _ev(
                "system.actor_removed_target",
                f"{actor} removed {target_str}",
                actor=actor,
                target=target_str,
            )
        return _ev("system.target_was_removed", f"{target_str} was removed", target=target_str)

    if event_type == IOSEventType.ADMIN_PROMOTED:
        if target_str in ("You", "you"):
            return _ev("system.admin_promoted_you", "You're now an admin")
        return _ev(
            "system.admin_promoted_other", f"{target_str} is now an admin", target=target_str
        )

    if event_type == IOSEventType.ADMIN_DEMOTED:
        if target_str in ("You", "you"):
            return _ev("system.admin_demoted_you", "You're no longer an admin")
        return _ev(
            "system.admin_demoted_other", f"{target_str} is no longer an admin", target=target_str
        )

    if event_type == IOSEventType.DESCRIPTION_CHANGED:
        if text:
            return _ev(
                "system.desc_changed_to",
                f'{actor} changed the group description to "{text}"',
                actor=actor,
                text=text,
            )
        return _ev("system.desc_changed", f"{actor} changed the group description", actor=actor)

    if event_type == IOSEventType.CONTACT_SHARED:
        contact_name = actor if actor and actor != "Someone" else target_str
        if contact_name and contact_name != "Someone":
            return _ev(
                "system.group_event",
                f"{contact_name} shared a contact",
            )
        return _ev("system.group_event", "Contact shared")

    if event_type == IOSEventType.DISAPPEARING_MESSAGES:
        secs = int(text) if text and text.isdigit() else 0
        return _format_disappearing_event(secs)

    if event_type in (IOSEventType.SETTINGS_CHANGED_36, IOSEventType.SETTINGS_CHANGED_37):
        return _ev("system.settings_changed", "Group settings changed")

    if event_type == IOSEventType.APPROVAL_CHANGE:
        return _ev(
            "system.approval_settings_changed",
            "Group membership approval settings changed",
        )

    if event_type == IOSEventType.ANNOUNCEMENT_MODE:
        if text and text.lower() == "false":
            return _ev(
                "system.announcement_all",
                "All participants can send messages in this group",
            )
        return _ev(
            "system.announcement_admins_only",
            "Only admins can send messages in this group",
        )

    if (
        text
        and not text.startswith("{")
        and "@lid" not in text
        and not text.isdigit()
        and "@s.whatsapp.net" not in text
    ):
        return text, None

    return _ev("system.group_event", "Group event")
