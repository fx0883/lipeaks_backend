"""Serializer mixin for entitlement-gated field stripping."""


class EntitlementAwareSerializerMixin:
    """
    Subclasses define `gated_fields = {'commentary': 'article_commentary'}`.
    When `context['entitlement_snapshot']` reports a feature disabled, the field
    is stripped from output instead of leaking premium payload data.
    """

    gated_fields = {}

    def to_representation(self, instance):
        data = super().to_representation(instance)
        snapshot = self.context.get("entitlement_snapshot")
        if not snapshot or not self.gated_fields:
            return data
        features = snapshot.get("features") or {}
        for field_name, feature_code in self.gated_fields.items():
            f_state = features.get(feature_code)
            if not f_state or not f_state.get("is_enabled", False):
                data.pop(field_name, None)
        return data
