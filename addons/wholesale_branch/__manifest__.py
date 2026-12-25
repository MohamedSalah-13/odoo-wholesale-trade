{
    'name': 'فروع تجارة الجملة',
    'summary': 'لكل فرع مخازنه ومستخدموه، والفرع يظهر على أمر البيع والتحويل المخزني والفاتورة',
    'version': '1.0.0',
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
