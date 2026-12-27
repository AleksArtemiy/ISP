from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin as BaseGroupAdmin, UserAdmin as BaseUserAdmin
from django.contrib.auth.models import Group
from django.db import transaction

from apps.audit.events import Action, event, subject_for

from .models import User, Role
from .admin_forms import ThrottledAdminAuthenticationForm


admin.site.login_form = ThrottledAdminAuthenticationForm


class AuditedAdminMixin:
    """Запись в журнал приложения вместе со штатным журналом Django."""

    def log_addition(self, request, obj, message):
        action = Action.USER_CREATE if isinstance(obj, User) else Action.REFERENCE_CREATE
        event(request, action, subject=subject_for(obj))
        return super().log_addition(request, obj, message)

    def log_change(self, request, obj, message):
        action = Action.USER_EDIT if isinstance(obj, User) else Action.REFERENCE_EDIT
        fields = [
            str(field)
            for item in message if "changed" in item
            for field in item["changed"]["fields"]
        ]
        if fields:
            event(request, action, subject=subject_for(obj), details=", ".join(fields))
        return super().log_change(request, obj, message)

    def log_deletions(self, request, queryset):
        for obj in queryset:
            action = Action.USER_DELETE if isinstance(obj, User) else Action.REFERENCE_DELETE
            event(request, action, subject=subject_for(obj))
        return super().log_deletions(request, queryset)

    @transaction.atomic
    def changelist_view(self, request, extra_context=None):
        # Массовое удаление выполняется из списка.
        return super().changelist_view(request, extra_context)


admin.site.unregister(Group)


@admin.register(Group)
class GroupAdmin(AuditedAdminMixin, BaseGroupAdmin):
    pass


class UserAdmin(AuditedAdminMixin, BaseUserAdmin):
    """Кастомный админ для User модели с email вместо username."""
    
    list_display = ('email', 'get_full_name', 'is_staff', 'is_active', 'created_at')
    list_filter = ('is_staff', 'is_active', 'created_at')
    search_fields = ('email', 'first_name', 'last_name')
    ordering = ('email',)
    
    fieldsets = (
        (None, {'fields': ('email', 'password')}),
        ('Личная информация', {'fields': ('first_name', 'last_name', 'patronymic', 'phone')}),
        ('Роль и учреждение', {'fields': ('role', 'institution')}),
        ('Permissions', {'fields': ('is_active', 'is_staff', 'is_superuser', 'groups', 'user_permissions')}),
        ('Dates', {'fields': ('last_login', 'created_at', 'updated_at')}),
    )
    
    add_fieldsets = (
        (None, {
            'classes': ('wide',),
            'fields': ('email', 'password1', 'password2'),
        }),
        ('Личная информация', {'fields': ('first_name', 'last_name', 'patronymic', 'phone')}),
        ('Permissions', {'fields': ('is_active', 'is_staff', 'is_superuser')}),
    )
    
    readonly_fields = ('created_at', 'updated_at', 'last_login')

    @transaction.atomic
    def user_change_password(self, request, id, form_url=""):
        return super().user_change_password(request, id, form_url)
    
    def get_full_name(self, obj):
        """Показывает полное имя пользователя в списке."""
        return obj.get_full_name()
    get_full_name.short_description = 'ФИО'


@admin.register(Role)
class RoleAdmin(AuditedAdminMixin, admin.ModelAdmin):
    list_display = ('id', 'code', 'name')
    search_fields = ('name',)
    readonly_fields = ('code',)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


admin.site.register(User, UserAdmin)
