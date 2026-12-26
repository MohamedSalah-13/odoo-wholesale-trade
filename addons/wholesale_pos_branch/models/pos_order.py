from odoo import models


class PosOrder(models.Model):
    _inherit = 'pos.order'

    # sudo: الكاشير قد لا يكون من فرع المحل، كمن يحل مكان زميله، فلا يرى تحويلات المحل ولا ينشئها.
    # والعميل دفع وأخذ بضاعته، فخروجها من المخزن لا يتوقف على صلاحيات الكاشير.

    def _create_order_picking(self):
        # ومن لا يرى تحويل الطلب يظنه غير موجود، فينشئه مرة ثانية.
        return super(PosOrder, self.sudo())._create_order_picking()

    def _get_pos_anglo_saxon_price_unit(self, product, quantity):
        # تكلفة ما خرج فعلًا، لا التكلفة الحالية للصنف.
        return super(PosOrder, self.sudo())._get_pos_anglo_saxon_price_unit(product, quantity)
