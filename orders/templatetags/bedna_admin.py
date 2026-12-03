from django import template
from django.contrib.admin.templatetags.admin_list import result_list

register = template.Library()


@register.inclusion_tag('admin/change_list_results.html')
def bedna_results(cl):
    context = result_list(cl)
    if 'behalter_nr' in cl.list_display:
        column_index = cl.list_display.index('behalter_nr')
        context['result_headers'][column_index]['text'] = 'LE-Nummer'
    return context
