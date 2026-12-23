from odoo import api, models


class CustomerStatement(models.TransientModel):
    _inherit = 'wholesale.customer.statement'

    @api.model
    def _get_move_label(self, move, is_credit):
        if move.pos_session_ids:
            return 'سداد من الكاشير' if is_credit else 'بيع آجل من الكاشير'
        if move.pos_payment_ids:
            return 'سداد من الكاشير' if is_credit else 'مبلغ مردود من الكاشير'
        return super()._get_move_label(move, is_credit)
