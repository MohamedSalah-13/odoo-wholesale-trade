{
    'name': 'كاشير تجارة الجملة',
    'summary': 'أسعار الجملة وحد الائتمان ومنع البيع تحت التكلفة داخل شاشة الكاشير',
    'version': '1.0.1',
    'category': 'Sales/Point of Sale',
    'license': 'LGPL-3',
    'depends': ['wholesale_trade', 'point_of_sale', 'pos_sale'],
    'assets': {
        # ملفات JavaScript التي تُحمَّل داخل شاشة الكاشير فقط.
        'point_of_sale._assets_pos': ['wholesale_pos/static/src/**/*'],
    },
}
