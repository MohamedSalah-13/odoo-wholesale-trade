from odoo import models


class PosOrderLine(models.Model):
    _inherit = 'pos.order.line'

    def _get_signed_amount(self, field='price_subtotal_incl'):
        """قيمة السطر بإشارته: المرتجع وخصم العربون بالسالب. أودو يحفظ قيم طلب المرتجع موجبة."""
        self.ensure_one()
        return abs(self[field]) * (-1 if self.qty * self.price_unit < 0 else 1)
