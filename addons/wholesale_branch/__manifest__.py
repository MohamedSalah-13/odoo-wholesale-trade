{
    'name': 'فروع تجارة الجملة',
    'summary': 'لكل فرع مخازنه ومستخدموه، ومستخدم الفرع يرى مستنداته فقط ويبيع من مخازنه',
    'version': '1.2.0',
    'category': 'Sales',
    'license': 'LGPL-3',
    # الفروع داخل شركة واحدة: العميل وحد ائتمانه ودينه وتكلفة الصنف تبقى واحدة لكل الفروع.
    'depends': ['wholesale_trade'],
    'data': [
        'security/ir.access.csv',
        'views/branch_views.xml',
        'views/stock_views.xml',
        'views/sale_order_views.xml',
        'views/account_move_views.xml',
    ],
}
