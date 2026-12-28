from django.db.models import OuterRef, StringAgg, Subquery, TextField, Value
from django.db.models.functions import Coalesce, Concat, NullIf, Trim

from apps.accounts.models import Role, User


def responsible_directors(institution_key="institution_id"):
    """Действующие директора учреждения в одном запросе с предписанием."""
    full_name = Trim(Concat("last_name", Value(" "), "first_name", Value(" "), "patronymic"))
    directors = (
        User.objects.filter(
            institution_id=OuterRef(institution_key),
            role__code=Role.Code.DIRECTOR,
            is_active=True,
        )
        .values("institution_id")
        .annotate(
            names=StringAgg(
                Coalesce(NullIf(full_name, Value("")), "email", output_field=TextField()),
                delimiter=Value(", "),
                order_by=("last_name", "first_name", "patronymic", "pk"),
            )
        )
        .values("names")
    )
    return Coalesce(Subquery(directors), Value("Директор не назначен"), output_field=TextField())
