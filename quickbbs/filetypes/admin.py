"""Django admin configuration for the filetypes app."""

from django.contrib import admin

from filetypes.models import filetypes


@admin.register(filetypes)
class AdminFiletypes(admin.ModelAdmin):
    """Admin interface for the filetypes registry (extension flags and icons)."""

    fields = (
        "fileext",
        "icon_filename",
        "color",
        "dark_bg_color",
        "generic",
        "filetype",
        "mimetype",
        "is_image",
        "is_archive",
        "is_pdf",
        "is_movie",
        "is_audio",
        "is_dir",
        "is_text",
        "is_html",
        "is_markdown",
        "is_link",
    )

    list_display = (
        "fileext",
        "icon_filename",
        "color",
        "dark_bg_color",
        "generic",
        "filetype",
        "mimetype",
        "is_image",
        "is_archive",
        "is_pdf",
        "is_movie",
        "is_audio",
        "is_dir",
        "is_text",
        "is_html",
        "is_markdown",
        "is_link",
    )

    list_filter = [
        "fileext",
        "generic",
        "is_image",
        "is_archive",
        "is_pdf",
        "is_movie",
        "is_audio",
        "is_dir",
        "is_text",
        "is_html",
        "is_markdown",
        "is_link",
    ]
