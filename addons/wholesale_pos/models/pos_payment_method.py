from odoo import models


class PosPaymentMethod(models.Model):
    _inherit = 'pos.payment.method'

    def _create_pay_later_payment_line(self, session, amount, account=None, message=None, partner=None, *args):
        """البيع الآجل لموظف في شركة دين على الشركة. أودو يسجله على الموظف، فيخرج من حد ائتمان الشركة."""
        return super()._create_pay_later_payment_line(
            session, amount, account, message, partner and partner.commercial_partner_id, *args)
