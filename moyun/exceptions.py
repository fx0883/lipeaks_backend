from common.exceptions.base import BusinessException
from .constants import HTTP_TO_BUSINESS_CODE


class MoyunBusinessException(BusinessException):
    def __init__(
        self,
        error_code: str,
        detail: str,
        status_code: int = 400,
        business_code: int | None = None,
        data: dict | None = None,
        extra: dict | None = None,
    ):
        self.status_code = status_code
        self.business_code = business_code if business_code is not None else HTTP_TO_BUSINESS_CODE.get(status_code, 4000)
        self.error_code = error_code
        merged = {**(data or {}), **(extra or {})}
        self.response_data = merged or None
        super().__init__(detail=detail, error_code=error_code, **merged)
