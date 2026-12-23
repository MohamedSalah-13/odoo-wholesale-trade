from odoo import api, fields, models

WHOLESALE_PRICE_FIELDS = ['half_wholesale_price', 'wholesale_price']


class ProductProduct(models.Model):
    _inherit = 'product.product'

    # شاشة الكاشير تعمل داخل المتصفح، ولا ترى إلا الحقول التي نرسلها لها هنا.
    @api.model
    def _load_pos_data_fields(self, config_id):
        return super()._load_pos_data_fields(config_id) + WHOLESALE_PRICE_FIELDS

    def _process_pos_ui_product_product(self, products, config_id):
        """لو عملة الكاشير مختلفة عن عملة الشركة نحوّل أسعار الجملة كما يحوّل أودو السعر العادي."""
        company = self.env.company
        if config_id.currency_id != company.currency_id:
            for product in products:
                for field in WHOLESALE_PRICE_FIELDS:
                    product[field] = company.currency_id._convert(
                        product[field], config_id.currency_id, company, fields.Date.today())
        return super()._process_pos_ui_product_product(products, config_id)
