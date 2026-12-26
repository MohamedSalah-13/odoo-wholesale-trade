from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain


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

    @api.model_create_multi
    def create(self, vals_list):
        branches = super().create(vals_list)
        if any(vals.get('user_ids') for vals in vals_list):
            self._forget_who_sees_what()
        return branches

    def write(self, vals):
        result = super().write(vals)
        if 'user_ids' in vals:
            self._forget_who_sees_what()
        return result

    def unlink(self):
        result = super().unlink()
        self._forget_who_sees_what()
        return result

    def _forget_who_sees_what(self):
        """أودو يحفظ شرط كل مستخدم (res.users._get_branch_domain) في ذاكرة السيرفر ولا يعيد حسابه.
        بدون هذا، من خرج من الفرع يظل يرى أوامره حتى يُعاد تشغيل البرنامج.
        """
        self.env.transaction.invalidate_access_cache()
        self.env.transaction.invalidate_ormcache()

    def _get_free_qty(self, product, order=None):
        """المتاح للبيع في كل مخازن الفرع: الموجود ناقص ما ينتظر الخروج منها. order: أمر لا نطرح بضاعته هو.
        لا يكفي طرح المحجوز: أمر من المحل بضاعته في المخزن الخلفي لا يحجز شيئًا حتى تُنقل، فتُباع مرتين.
        """
        self.ensure_one()
        if not self.warehouse_ids:
            return 0.0                       # القائمة الفارغة عند أودو تعني كل مخازن الشركة
        product = product.with_context(warehouse_id=self.warehouse_ids.ids)
        leaves_the_branch = product._get_domain_locations()[2]
        moves = self.env['stock.move'].search(leaves_the_branch & Domain([
            ('product_id', '=', product.id),
            ('state', 'in', ('waiting', 'confirmed', 'partially_available', 'assigned')),
            ('id', 'not in', order.picking_ids.move_ids.ids if order else [])]))
        leaving = 0.0
        for move in moves:
            supply = move.move_orig_ids
            if supply.filtered(lambda move: move.state not in ('done', 'cancel')) \
                    or (move.procure_method == 'make_to_order' and not supply):
                # بضاعته لم تصل بعد، من فرع آخر أو من المورد، فلا يأخذ من الموجود إلا ما حُجز له.
                leaving += move.uom_id._compute_quantity(move.quantity, product.uom_id)
            else:
                leaving += move.product_qty
        return product.qty_available - leaving

    @api.ondelete(at_uninstall=False)
    def _unlink_except_has_warehouses(self):
        # حذف الفرع يمسحه من كل أوامره وفواتيره القديمة، فلا يحدث بضغطة واحدة.
        for branch in self.filtered('warehouse_ids'):
            raise UserError(
                'لا يمكن حذف الفرع "%s" وله مخازن. أرشفه، أو انقل مخازنه إلى فرع آخر أولًا.' % branch.name)
