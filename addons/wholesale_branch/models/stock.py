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
    branch_transfer_id = fields.Many2one(
        'wholesale.branch.transfer', 'تحويل بين الفروع', readonly=True, copy=False, index='btree_not_null',
        ondelete='restrict')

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

    # إذنا التحويل بين الفروع: ما يحدث لهما يحدث للتحويل، حتى لو صدّقهما المستخدم من شاشة المخزن.

    def _check_backorder(self):
        # ما لم يخرج أو لم يصل يُسجَّل في التحويل نفسه، فلا نسأل عنه ولا نفتح له إذنًا آخر.
        return super()._check_backorder().filtered(lambda picking: not picking.branch_transfer_id)

    def _action_done(self):
        between = self.filtered('branch_transfer_id')
        if not between:
            return super()._action_done()
        if self - between:
            super(StockPicking, self - between)._action_done()
        # sudo: خروج البضاعة يكتب إذن استلامها في مخزن الفرع الآخر. وenv.user يبقى كما هو.
        for picking in between.sudo():
            picking.branch_transfer_id._before_goods_move(picking)
        super(StockPicking, between.with_context(cancel_backorder=True))._action_done()
        for picking in between.sudo():
            picking.branch_transfer_id._after_goods_move(picking)
        return True

    def action_cancel(self):
        if not self.env.su:
            self._refuse_between_branches('ألغِ التحويل نفسه، أو سجّل فيه ما وصل')
        return super().action_cancel()

    def _create_return(self):
        self._refuse_between_branches('لإرجاع البضاعة اكتب تحويلًا بالعكس')
        return super()._create_return()

    @api.ondelete(at_uninstall=False)
    def _unlink_except_between_branches(self):
        self._refuse_between_branches('ألغِ التحويل نفسه')

    def _refuse_between_branches(self, instead):
        for picking in self.filtered('branch_transfer_id'):
            raise UserError('الإذن %s جزء من تحويل بين الفروع: %s. %s.' % (
                picking.name, picking.branch_transfer_id.sudo().name, instead))


class StockMove(models.Model):
    _inherit = 'stock.move'

    branch_transfer_line_id = fields.Many2one(
        'wholesale.branch.transfer.line', readonly=True, copy=False, index='btree_not_null', ondelete='restrict')
