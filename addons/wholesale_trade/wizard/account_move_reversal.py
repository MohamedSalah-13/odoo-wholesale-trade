from odoo import models


class AccountMoveReversal(models.TransientModel):
    _inherit = 'account.move.reversal'

    def reverse_moves(self, is_modify=False):
        """زر "عكس وإنشاء فاتورة" يلغي الفاتورة ويفتح بديلًا لها. البضاعة عند العميل ولم ترجع."""
        earlier = self.move_ids.reversal_move_ids
        action = super().reverse_moves(is_modify)
        if is_modify:
            (self.move_ids.reversal_move_ids - earlier).is_correction = True
        return action
