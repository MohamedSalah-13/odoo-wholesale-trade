from odoo import api, fields, models
from odoo.exceptions import ValidationError


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    # سعر القطاعي هو "سعر البيع" الأصلي في أودو (list_price)، فلا نكرره.
    half_wholesale_price = fields.Float(
        'سعر نص الجملة', digits='Product Price',
        help='لوحدة القياس الأساسية. اتركه صفرًا لاستخدام سعر البيع العادي.',
    )
    wholesale_price = fields.Float(
        'سعر الجملة', digits='Product Price',
        help='لوحدة القياس الأساسية. اتركه صفرًا لاستخدام سعر البيع العادي.',
    )

    @api.constrains('half_wholesale_price', 'wholesale_price')
    def _check_wholesale_prices(self):
        for product in self:
            if product.half_wholesale_price < 0 or product.wholesale_price < 0:
                raise ValidationError('سعر الجملة لا يمكن أن يكون سالبًا.')
