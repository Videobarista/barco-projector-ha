"""Translated errors raised by the actions of the Barco Cinema Projector integration."""

from __future__ import annotations

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .const import DOMAIN


def command_failed(key: str, err: Exception, **placeholders: str) -> HomeAssistantError:
    """Return the error for a command the projector or the ICMP did not carry out."""
    return HomeAssistantError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={**placeholders, "error": str(err)},
    )


def invalid_input(key: str, err: Exception, **placeholders: str) -> ServiceValidationError:
    """Return the error for input that is refused before anything is sent."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={**placeholders, "error": str(err)},
    )


def wrong_target(key: str, action: str) -> ServiceValidationError:
    """Return the error for an action sent to the media player that cannot run it."""
    return ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key=key,
        translation_placeholders={"action": action},
    )
