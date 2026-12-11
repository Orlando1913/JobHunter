from collections.abc import Mapping

from twilio.request_validator import RequestValidator


def validate_twilio_signature(
    auth_token: str,
    public_url: str,
    parameters: Mapping[str, str],
    signature: str,
) -> bool:
    return RequestValidator(auth_token).validate(
        public_url,
        parameters,
        signature,
    )
