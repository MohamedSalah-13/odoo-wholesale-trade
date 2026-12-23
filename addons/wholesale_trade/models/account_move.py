from odoo import fields, models


class AccountMove(models.Model):
    _inherit = 'account.move'

    # إشعار دائن لتصحيح فاتورة، وليس لبضاعة رجعت. يحدده زر "عكس وإنشاء فاتورة".
    is_correction = fields.Boolean('تصحيح فاتورة', readonly=True, copy=False)
