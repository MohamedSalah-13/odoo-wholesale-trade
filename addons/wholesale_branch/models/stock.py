from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError


class StockWarehouse(models.Model):
    _inherit = 'stock.warehouse'

    branch_id = fields.Many2one(
        'wholesale.branch', 'الفرع', check_company=True, index='btree_not_null', ondelete='restrict')

    @api.model_create_multi
    def create(self, vals_list):
        if any(vals.get('branch_id') for vals in vals_list):
            self._check_may_change_branch()
        return super().create(vals_list)

    def write(self, vals):
        # شاشة المخزن ترسل الحقل مع أي حفظ، فنفحص فقط لو تغيّرت قيمته.
        if 'branch_id' in vals and any(warehouse.branch_id.id != vals['branch_id'] for warehouse in self):
            self._check_may_change_branch()
        return super().write(vals)

    def _check_may_change_branch(self):
        """مخازن الفرع جزء من تعريفه، فمن يغيّرها هو من يغيّر الفروع: مدير الإعدادات، وليس أمين المخزن."""
        if not self.env.su and not self.env.user.has_group('base.group_system'):
            raise AccessError('ربط المخزن بفرع لمدير الإعدادات فقط.')


class StockPicking(models.Model):
    _inherit = 'stock.picking'

    # فرع المخزن الذي تتم فيه الحركة: الاستلام في مخزنه، والتسليم من مخزنه.
    branch_id = fields.Many2one(
        related='picking_type_id.warehouse_id.branch_id', store=True, index='btree_not_null')
    # النوع الافتراضي في شاشات الاستلام والتسليم من فرع المستخدم. أودو يأخذ أول مخزن في الشركة.
    picking_type_id = fields.Many2one(default=lambda self: self._default_picking_type_id())

    def _default_picking_type_id(self):
        code = self.env.context.get('restricted_picking_type_code')
        branches = self.env.user.sudo().branch_ids
        own_type = code and branches and self.env['stock.picking.type'].search([
            ('code', '=', code), ('company_id', '=', self.env.company.id),
            ('warehouse_id.branch_id', 'in', branches.ids)], limit=1)
        return own_type.id if own_type else super()._default_picking_type_id()

    def button_validate(self):
        """من يرى تحويل فرع آخر لأنه يخص أمره لا يصدّقه: البضاعة عند الفرع الآخر، وهو من يعرف أنها خرجت."""
        user = self.env.user
        others = self.sudo().branch_id - user.sudo().branch_ids
        if others and not self.env.su and not user._sees_all_branches():
            raise UserError('بضاعة هذا التحويل في فرع: %s، ويصدّقه أمين مخزن الفرع.' % '، '.join(others.mapped('name')))
        return super().button_validate()
