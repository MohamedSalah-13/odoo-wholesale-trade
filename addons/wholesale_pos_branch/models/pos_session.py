from odoo import models


class PosSession(models.Model):
    _inherit = 'pos.session'

    def _create_picking_at_end_of_session(self):
        # sudo: كما في pos.order، لو البضاعة تخرج من المخزن عند إغلاق الوردية.
        return super(PosSession, self.sudo())._create_picking_at_end_of_session()
