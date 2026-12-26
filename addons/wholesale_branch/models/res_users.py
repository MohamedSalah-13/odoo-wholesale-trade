from odoo import fields, models

# من يعمل للشركة كلها. لو أُضيف إلى فرع يرى فرعه فقط، مثل مدير الفرع.
WHOLE_COMPANY_GROUPS = (
    'sales_team.group_sale_manager', 'account.group_account_invoice', 'account.group_account_readonly')


class ResUsers(models.Model):
    _inherit = 'res.users'

    # الوجه الآخر لحقل المستخدمين في شاشة الفرع. والمؤرشف معه: لو خرج من هنا
    # لأصبح مدير الفرع المغلق "بلا فرع" فيرى كل الفروع.
    branch_ids = fields.Many2many(
        'wholesale.branch', 'res_users_wholesale_branch_rel', 'res_users_id', 'wholesale_branch_id',
        string='الفروع', context={'active_test': False})

    def write(self, vals):
        result = super().write(vals)
        if 'branch_ids' in vals:
            self.env['wholesale.branch']._forget_who_sees_what()
        return result

    def _sees_all_branches(self):
        self.ensure_one()
        if self.has_group('base.group_system'):
            return True   # هو من يوزّع المستخدمين على الفروع
        return not self.sudo().branch_ids and any(self.has_group(group) for group in WHOLE_COMPANY_GROUPS)

    def _get_branch_domain(self, branch_field='branch_id'):
        """شرط المستندات التي يراها المستخدم، تستخدمه security/ir.access.csv.
        مستند بلا فرع يراه الجميع: مخزن لم يُربط بفرع، أو دفعة، أو قيد محاسبي.
        """
        # العميل في الموقع له قواعده: يرى طلباته هو، من أي فرع.
        if not self._is_internal() or self._sees_all_branches():
            return []
        return ['|', (branch_field, '=', False), (branch_field, 'in', self.sudo().branch_ids.ids)]

    def _get_transfer_branch_domain(self):
        """تحويلات فروعه، ومعها كل تحويلات الأوامر التي يراها، ولو خرجت بضاعتها من فرع آخر.
        إلغاء الأمر وتحصيله في الكاشير يغيّران تحويلاته، وما لا يراه المستخدم يبقى كما هو
        دون رسالة: يُلغى الأمر وبضاعته تخرج. أما التصديق ففي button_validate.
        """
        own = self._get_branch_domain()
        return own and ['|', *own, *self._get_branch_domain('sale_id.branch_id')]

    def _get_between_branch_domain(self, prefix=''):
        """التحويل بين فرعين يراه كل منهما."""
        if self._sees_all_branches():
            return []
        branches = self.sudo().branch_ids.ids
        return ['|', (prefix + 'branch_id', 'in', branches), (prefix + 'dest_branch_id', 'in', branches)]

    def _get_sales_warehouse_domain(self):
        """المخازن التي يبيع منها: مخازن فروعه فقط. ومن ليس لفرعه مخزن بعد، أو لا فرع له،
        يبيع من المخازن التي لم تُربط بفرع، حتى لا يتوقف البيع أثناء إعداد الفروع.
        """
        if not self._is_internal() or self._sees_all_branches():
            return []
        branches = self.sudo().branch_ids
        return [('branch_id', 'in', branches.ids)] if branches.warehouse_ids else [('branch_id', '=', False)]

    def _get_default_warehouse_id(self):
        """مخزن الأمر الجديد من المخازن التي يبيع منها. أودو يعطي الجميع أول مخزن في الشركة، وقد يكون لفرع آخر."""
        warehouse = super()._get_default_warehouse_id()
        if not self:
            return warehouse                 # أمر لم يُحدد بائعه بعد
        branches = self.sudo().branch_ids
        # مدير الإعدادات يبيع من أي مخزن، لكن لو له فرع فأوامره تبدأ فيه.
        domain = self._get_sales_warehouse_domain() or (branches and [('branch_id', 'in', branches.ids)])
        if not domain or warehouse.sudo().filtered_domain(domain):
            return warehouse
        return self.env['stock.warehouse'].search(
            [('company_id', '=', self.env.company.id), *domain], limit=1) or warehouse
