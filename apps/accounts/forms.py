"""
Формы пользовательского профиля.

Профиль редактируется через ModelForm, чтобы модельные ограничения,
валидация email и ограничения загрузки аватара выполнялись на сервере,
а не только средствами HTML.
"""

from io import BytesIO

from django import forms
from django.core.files.base import ContentFile
from PIL import Image, ImageOps, UnidentifiedImageError

from .models import User


MAX_AVATAR_BYTES = 5 * 1024 * 1024
MAX_AVATAR_SIDE = 4096
MAX_AVATAR_PIXELS = 16_000_000

_ALLOWED_AVATAR_FORMATS = {
    "JPEG": ("JPEG", ".jpg"),
    "PNG": ("PNG", ".png"),
    "WEBP": ("WEBP", ".webp"),
}


class ProfileForm(forms.ModelForm):
    """
    Безопасная форма редактирования собственного профиля.

    Поля роли, учреждения и системных прав отсутствуют намеренно:
    пользователь не может повысить привилегии через POST профиля.

    Аватар:
        - максимум 5 МиБ;
        - только JPEG/PNG/WebP;
        - не более 4096 px по стороне и 16 млн пикселей;
        - анимированные изображения запрещены;
        - файл декодируется Pillow и заново кодируется, что удаляет
          произвольные хвосты/метаданные и нормализует расширение.
    """

    avatar = forms.FileField(
        required=False,
        label="Аватар",
        widget=forms.FileInput(
            attrs={
                "accept": ".jpg,.jpeg,.png,.webp",
            }
        ),
    )

    class Meta:
        model = User
        fields = (
            "first_name",
            "last_name",
            "patronymic",
            "email",
            "phone",
            "avatar",
        )
        labels = {
            "first_name": "Имя",
            "last_name": "Фамилия",
            "patronymic": "Отчество",
            "email": "Email",
            "phone": "Телефон",
        }
        widgets = {
            "first_name": forms.TextInput(),
            "last_name": forms.TextInput(),
            "patronymic": forms.TextInput(),
            "email": forms.EmailInput(),
            "phone": forms.TextInput(
                attrs={
                    "type": "tel",
                    "placeholder": "+7 (___) ___-__-__",
                }
            ),
        }

    def clean_email(self):
        """
        Нормализует email и запрещает дубликаты без ответа HTTP 500.

        Проверка выполняется без учёта регистра, чтобы нельзя было создать
        практически одинаковые логины только различием регистра символов.
        """
        email = self.cleaned_data["email"].strip()
        email = User.objects.normalize_email(email)

        duplicate = (
            User.objects.filter(email__iexact=email)
            .exclude(pk=self.instance.pk)
            .exists()
        )
        if duplicate:
            raise forms.ValidationError(
                "Пользователь с таким email уже существует."
            )

        return email

    def clean_first_name(self):
        """Не позволяет сохранить пустое имя."""
        value = self.cleaned_data["first_name"].strip()
        if not value:
            raise forms.ValidationError("Имя обязательно.")
        return value

    def clean_last_name(self):
        """Не позволяет сохранить пустую фамилию."""
        value = self.cleaned_data["last_name"].strip()
        if not value:
            raise forms.ValidationError("Фамилия обязательна.")
        return value

    def clean_patronymic(self):
        """Нормализует необязательное отчество."""
        return (self.cleaned_data.get("patronymic") or "").strip()

    def clean_phone(self):
        """Нормализует необязательный телефон."""
        return (self.cleaned_data.get("phone") or "").strip()

    def clean_avatar(self):
        """
        Проверяет и нормализует загруженный аватар.

        Возвращается новый ContentFile с безопасным расширением, поэтому
        оригинальное имя пользователя не используется для выдачи файла.
        """
        avatar = self.cleaned_data.get("avatar")
        if not avatar:
            return avatar

        if avatar.size > MAX_AVATAR_BYTES:
            raise forms.ValidationError(
                "Размер аватара не должен превышать 5 МБ."
            )

        try:
            avatar.seek(0)
            with Image.open(avatar) as source:
                image_format = (source.format or "").upper()

                if image_format not in _ALLOWED_AVATAR_FORMATS:
                    raise forms.ValidationError(
                        "Разрешены только изображения JPEG, PNG и WebP."
                    )

                width, height = source.size
                if (
                    width <= 0
                    or height <= 0
                    or width > MAX_AVATAR_SIDE
                    or height > MAX_AVATAR_SIDE
                    or width * height > MAX_AVATAR_PIXELS
                ):
                    raise forms.ValidationError(
                        "Слишком большое разрешение аватара."
                    )

                if getattr(source, "is_animated", False):
                    raise forms.ValidationError(
                        "Анимированные аватары не поддерживаются."
                    )

                source.load()
                normalized = ImageOps.exif_transpose(source)

                save_format, extension = _ALLOWED_AVATAR_FORMATS[
                    image_format
                ]

                if save_format == "JPEG":
                    normalized = normalized.convert("RGB")
                    save_kwargs = {
                        "quality": 90,
                        "optimize": True,
                    }
                elif save_format == "WEBP":
                    mode = (
                        "RGBA"
                        if "A" in normalized.getbands()
                        else "RGB"
                    )
                    normalized = normalized.convert(mode)
                    save_kwargs = {
                        "quality": 90,
                        "method": 4,
                    }
                else:
                    mode = (
                        "RGBA"
                        if (
                            "A" in normalized.getbands()
                            or "transparency" in normalized.info
                        )
                        else "RGB"
                    )
                    normalized = normalized.convert(mode)
                    save_kwargs = {
                        "optimize": True,
                    }

                output = BytesIO()
                normalized.save(
                    output,
                    format=save_format,
                    **save_kwargs,
                )

        except forms.ValidationError:
            raise
        except (
            Image.DecompressionBombError,
            UnidentifiedImageError,
            OSError,
            ValueError,
        ) as exc:
            raise forms.ValidationError(
                "Файл не является корректным изображением."
            ) from exc
        finally:
            try:
                avatar.seek(0)
            except (AttributeError, OSError):
                pass

        data = output.getvalue()
        if len(data) > MAX_AVATAR_BYTES:
            raise forms.ValidationError(
                "После обработки размер аватара превышает 5 МБ."
            )

        return ContentFile(
            data,
            name=f"avatar{extension}",
        )
