from odoo import api, models


class CustomerStatement(models.TransientModel):
    _inherit = 'wholesale.customer.statement'

    @api.model
    def _get_move_label(self, move, is_credit):
        # عند إغلاق الوردية ينقل أودو البيع الآجل إلى حساب العميل بقيد مستقل، مقابله في فاتورة الوردية.
        lines = move.line_ids
        matched_lines = lines.matched_debit_ids.debit_move_id | lines.matched_credit_ids.credit_move_id
        if move.move_type == 'entry' and matched_lines.move_id.pos_session_ids:
            return 'مرتجع من الكاشير' if is_credit else 'بيع آجل من الكاشير'
        if move.origin_payment_id.pos_session_id or move.statement_line_id.pos_session_id:
            return 'سداد من الكاشير' if is_credit else 'مبلغ مردود من الكاشير'
        return super()._get_move_label(move, is_credit)
