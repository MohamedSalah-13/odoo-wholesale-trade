from odoo import api, fields, models
from odoo.exceptions import UserError


class Branch(models.Model):
    """فرع للمحل داخل الشركة نفسها: له مخازنه ومستخدموه.
    العميل وحد ائتمانه ودينه وتكلفة الصنف لا تتبع الفرع، فهي واحدة للشركة كلها.
    """

    _name = 'wholesale.branch'
    _description = 'فرع'
    _order = 'name, id'
    _check_company_auto = True

    name = fields.Char('اسم الفرع', required=True)
    active = fields.Boolean('نشط', default=True)
    company_id = fields.Many2one(
        'res.company', 'الشركة', required=True, default=lambda self: self.env.company)
    # المخزن يتبع فرعًا واحدًا، فالرابط محفوظ على المخزن نفسه.
    warehouse_ids = fields.One2many('stock.warehouse', 'branch_id', 'المخازن', check_company=True)
    user_ids = fields.Many2many(
        'res.users', string='المستخدمون', check_company=True, domain="[('share', '=', False)]")

    _name_uniq = models.Constraint('unique(company_id, name)', 'يوجد فرع آخر بهذا الاسم.')

    @api.ondelete(at_uninstall=False)
    def _unlink_except_has_warehouses(self):
        # حذف الفرع يمسحه من كل أوامره وفواتيره القديمة، فلا يحدث بضغطة واحدة.
        for branch in self.filtered('warehouse_ids'):
            raise UserError(
                'لا يمكن حذف الفرع "%s" وله مخازن. أرشفه، أو انقل مخازنه إلى فرع آخر أولًا.' % branch.name)
