{
    'name': 'تجارة الجملة والتوزيع',
    'summary': 'أسعار قطاعي ونص جملة وجملة، حد ائتمان ملزم، منع البيع تحت التكلفة، كشف حساب عميل، شاشة ديون العملاء',
    'version': '1.4.0',
    'category': 'Sales',
    'license': 'LGPL-3',
    # المشتريات والمخازن والمبيعات جاهزة في أودو. نحن نضيف فوقها فقط.
    # sale_stock و purchase_stock يربطانها ببعض، ومعهما stock_account الذي يحسب تكلفة الصنف.
    'depends': ['sale_management', 'sale_stock', 'purchase_stock', 'contacts'],
    'data': [
        'security/ir.access.csv',
        'data/settings_data.xml',
        'report/customer_statement_report.xml',
        'wizard/customer_statement_views.xml',
        'report/customer_debt_report.xml',
        'report/customer_debt_views.xml',
        'views/product_views.xml',
        'views/res_partner_views.xml',
        'views/sale_order_views.xml',
    ],
    'application': True,
}
