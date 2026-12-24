from odoo import api, models

WHOLESALE_PRICE_FIELDS = ['half_wholesale_price', 'wholesale_price']


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    # شاشة الكاشير تعمل داخل المتصفح، ولا ترى إلا الحقول التي نرسلها لها هنا.
    @api.model
    def _load_pos_data_fields(self, config):
        return super()._load_pos_data_fields(config) + WHOLESALE_PRICE_FIELDS

    @api.model
    def _load_pos_data_read(self, records, config):
        """لو عملة الكاشير مختلفة عن عملة الشركة نحوّل أسعار الجملة كما يحوّل أودو السعر العادي."""
        products = super()._load_pos_data_read(records, config)
        for field in WHOLESALE_PRICE_FIELDS:
            self._convert_pos_data_currency(products, config, field, 'currency_id')
        return products
