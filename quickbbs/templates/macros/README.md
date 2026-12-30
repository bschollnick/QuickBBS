# QuickBBS Template Macros

**Date Created:** 2025-12-21  
**Last Updated:** 2026-12-29  
**Last Reviewed:** 2026-12-29

This directory contains the Jinja2 macros that the QuickBBS templates share. The
comment above each macro lists its arguments.

## Macro Files

| File | Macro | Renders |
| --- | --- | --- |
| `breadcrumb.jinja` | `show_breadcrumb_nav` | Breadcrumb trail, and the page title below it |
| | `show_breadcrumb_item` | One breadcrumb link |
| `favorite.jinja` | `show_favorite_star` | Star button that adds or removes a favorite |
| `gallery.jinja` | `show_gallery_item_card` | One card of the gallery grid |
| `htmx.jinja` | `show_nav_link` | Link that loads its page through HTMX |
| | `show_htmx_attrs` | HTMX attributes for a link written by hand |
| | `show_partial_wrapper` | Page content, with a `<title>` when HTMX requested it |
| `metadata.jinja` | `show_icon_text` | One icon with its value |
| | `show_item_metadata` | Counts, date, size and duration of one card |
| `pagination.jinja` | `show_first_page_button`, `show_previous_page_button`, `show_next_page_button`, `show_last_page_button` | One sidebar page button each |
| | `show_page_selector_standalone` | Page dropdown |
| | `show_smart_page_options` | Dropdown options for a listing of more than 20 pages |

## Using A Macro

Import the macros a template needs at its top, then call them:

```jinja
{% from 'macros/htmx.jinja' import show_nav_link, show_htmx_attrs %}
{% from 'macros/metadata.jinja' import show_icon_text, show_item_metadata %}

{{ show_nav_link("/albums/photos/", "Photos", css_class="button is-primary") }}
<a href="{{ url }}" hx-get="{{ url }}" {{ show_htmx_attrs()|safe }}>Photos</a>

{{ show_icon_text('far fa-calendar', '12/05/25 14:30') }}
{{ show_item_metadata(item, fromtimestamp) }}
```

An imported macro does not see the page's variables, so pass it every value it
needs, such as `csrf_token` or `request`.

## Testing

The macros need the Jinja2 engine. This prints a link, in `python manage.py shell`:

```python
from django.template import engines

template = engines["Jinja2"].from_string(
    "{% from 'macros/htmx.jinja' import show_nav_link %}"
    "{{ show_nav_link('/albums/photos/', 'Photos') }}"
)
print(template.render({}))
```

The tests that cover the rendered pages are in `frontend/tests/`.

## See Also

- [Jinja2 documentation on macros](https://jinja.palletsprojects.com/en/stable/templates/#macros)
