from django.contrib.auth.models import (
    AbstractBaseUser,
    BaseUserManager,
    PermissionsMixin,
)
from django.db import models

from apps.institutions.models import Institution


class Role(models.Model):
    """
    Модель роли, связанная с таблицей 'roles' в БД.
    """

    class Code(models.TextChoices):
        ADMIN = "ADMIN", "Администратор"
        COMMITTEE = "COMMITTEE", "Комитет образования"
        DIRECTOR = "DIRECTOR", "Директор учреждения"

    id = models.AutoField(primary_key=True)
    name = models.CharField(max_length=100)
    code = models.CharField(
        max_length=50,
        choices=Code.choices,
        unique=True,
        db_column="code",
    )

    class Meta:
        db_table = "roles"
        managed = True
        verbose_name = "Роль"
        verbose_name_plural = "Роли"

    def __str__(self) -> str:
        return self.name


class UserManager(BaseUserManager):
    """
    Менеджер для кастомной модели пользователя.
    """

    def create_user(self, email, password=None, **extra_fields) -> "User":
        if not email:
            raise ValueError("Email обязателен")

        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields) -> "User":
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        if extra_fields["is_staff"] is not True or extra_fields["is_superuser"] is not True:
            raise ValueError("Суперпользователь должен иметь is_staff=True и is_superuser=True")
        return self.create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    """
    Кастомная модель пользователя, связанная с таблицей 'users'.
    """

    last_name = models.CharField(max_length=255)
    first_name = models.CharField(max_length=255)
    patronymic = models.CharField(max_length=255, blank=True, null=True)
    email = models.EmailField(unique=True, blank=False, null=False)
    phone = models.CharField(max_length=30, blank=True, null=True)

    avatar = models.ImageField(
        upload_to="avatars/",
        blank=True,
        null=True,
        verbose_name="Аватар",
    )

    password = models.CharField(max_length=255, db_column="password_hash")

    role = models.ForeignKey(
        Role,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        default=None,
    )

    institution = models.ForeignKey(
        Institution,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        default=None,
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Настройки пользователя
    notify_email = models.BooleanField(default=True, verbose_name="Email-уведомления")
    notify_deadlines = models.BooleanField(default=True, verbose_name="Напоминания о сроках")
    notify_overdue_daily = models.BooleanField(default=False, verbose_name="Ежедневная сводка по просроченным")
    compact_tables = models.BooleanField(default=False, verbose_name="Компактные таблицы")
    show_funding = models.BooleanField(default=True, verbose_name="Показывать финансирование")
    auto_refresh_dashboard = models.BooleanField(default=False, verbose_name="Автообновление дашборда")

    is_staff = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    last_login = models.DateTimeField(blank=True, null=True)
    is_superuser = models.BooleanField(default=False)

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["last_name", "first_name"]

    class Meta:
        db_table = "users"
        managed = True
        verbose_name = "Пользователь"
        verbose_name_plural = "Пользователи"

    def __str__(self) -> str:
        return self.email or f"{self.last_name} {self.first_name}"

    def get_full_name(self) -> str:
        return (
            f"{self.last_name} "
            f"{self.first_name} "
            f"{self.patronymic or ''}"
        ).strip()

    def get_short_name(self) -> str:
        return self.first_name


class LoginThrottle(models.Model):
    """Shared PostgreSQL counters; no raw email/IP, no passwords."""
    key = models.CharField(max_length=64, primary_key=True)
    attempts = models.PositiveIntegerField(default=0)
    started_at = models.DateTimeField()

    class Meta:
        indexes = [models.Index(fields=["started_at"], name="login_throttle_ttl_idx")]