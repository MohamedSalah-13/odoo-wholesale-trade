import json
from collections import defaultdict

from odoo import fields, models
from odoo.exceptions import UserError
from odoo.tools import SQL, split_every

# خانة العمر ← أقصى تأخير فيها بالأيام، من الأحدث إلى الأقدم. آخر خانة بلا نهاية.
AGES = {'not_due': 0, 'late_30': 30, 'late_60': 60, 'late_90': 90, 'late_older': float('inf')}


class CustomerDebt(models.Model):
    """سطر لكل عميل عليه دين. ليس له جدول: الأرقام تُحسب مع كل فتح للشاشة، فلا تظهر قديمة أبدًا.
    الدين هنا هو نفسه الذي يمنع البيع في _get_credit_limit_problem، ورقم السطر هو رقم العميل.
    """

    _name = 'wholesale.customer.debt'
    _description = 'ديون العملاء'
    _auto = False
    _rec_name = 'partner_id'
    _order = 'total desc, id'

    partner_id = fields.Many2one('res.partner', 'العميل')
    currency_id = fields.Many2one('res.currency', 'العملة')
    invoiced = fields.Monetary('فواتير لم تُدفع')
    uninvoiced = fields.Monetary(
        'بيع لم يُفوتر', help='طلبات مؤكدة لم تصدر فاتورتها، والبيع الآجل في وردية كاشير لم تُغلق.')
    total = fields.Monetary('الإجمالي')
    credit_limit = fields.Monetary('حد الائتمان')
    remaining = fields.Monetary('المتبقي من الحد')
    state = fields.Selection(
        [('over', 'تجاوز الحد'), ('within', 'في الحد'), ('no_limit', 'بلا حد')], 'الموقف')
    not_due = fields.Monetary('لم يحن موعدها')
    late_30 = fields.Monetary('متأخر 1–30')
    late_60 = fields.Monetary('31–60')
    late_90 = fields.Monetary('61–90')
    late_older = fields.Monetary('أكثر من 90')

    @property
    def _table_sql(self):
        """نحسب بدوال أودو والمشروع، ثم نعطي الناتج لقاعدة البيانات كأنه جدول.
        هكذا يعمل البحث والترتيب والتصدير كأي شاشة، بلا SQL يكرر حساب الدين.
        """
        columns = SQL(', ').join(
            SQL('%s %s', SQL.identifier(field.name), SQL(field.column_type[1]))
            for field in self._fields.values() if field.store)
        return SQL('(SELECT * FROM json_to_recordset(%s) AS debt(%s))', json.dumps(self._get_debts()), columns)

    def _get_debts(self):
        """قيم السطور. كل العملاء دفعة واحدة، فلا يزيد عدد الاستعلامات مع زيادتهم."""
        company = self.env.company
        currency = company.currency_id
        # البحث بصلاحية المستخدم. ثم sudo: مدير المبيعات لا يقرأ حقول الحسابات،
        # ومن يفتح الشاشة محدد في ملف الصلاحيات.
        customers = self.env['res.partner'].search([
            ('active', 'in', [True, False]),                               # المؤرشف قد يكون عليه دين
            '|', ('is_company', '=', True), ('parent_id', '=', False),     # الفرع محسوب على الشركة الأم
        ]).sudo()
        # الحقول التي نحتاجها فقط، وليس كل بيانات العميل. وأودو يقرأ العملة مع كل رصيد،
        # فنجهزها للكل أولًا حتى لا يصبح لكل عميل استعلام.
        customers.fetch(['company_id', 'commercial_partner_id', 'credit_limit'])
        customers.mapped('currency_id')
        # جمع أودو للأرصدة يبطؤ بشدة لو زاد المدينون في المرة الواحدة: 5000 مدين في 5.5 ثانية، وعلى دفعات في 0.7.
        for batch in split_every(200, customers.ids, customers.browse):
            batch.mapped('credit')
        open_invoices = self._get_open_invoices(customers)
        debts = []
        for customer in customers:
            invoiced, uninvoiced = currency.round(customer.credit), currency.round(customer.credit_to_invoice)
            total = currency.round(invoiced + uninvoiced)
            if total <= 0:
                continue
            limit = company.account_use_credit_limit and customer.credit_limit
            debts.append({
                'id': customer.id,
                'partner_id': customer.id,
                'currency_id': currency.id,
                'invoiced': invoiced,
                'uninvoiced': uninvoiced,
                'total': total,
                'credit_limit': limit or None,
                'remaining': currency.round(limit - total) if limit else None,
                'state': 'no_limit' if not limit else 'over' if currency.compare_amounts(total, limit) > 0 else 'within',
                **self._split_by_age(invoiced, open_invoices[customer.id], currency),
            })
        return debts

    def _get_open_invoices(self, customers):
        """{رقم العميل: {خانة العمر: ما لم يُدفع من فواتيرها}}، بالشروط التي يحسب بها أودو الحقل credit."""
        today = fields.Date.context_today(self)
        amounts = defaultdict(lambda: dict.fromkeys(AGES, 0.0))
        groups = self.env['account.move.line'].sudo()._read_group([
            ('partner_id', 'in', customers.ids),
            ('company_id', 'child_of', self.env.company.root_id.id),
            ('parent_state', '=', 'posted'),
            ('account_id.account_type', '=', 'asset_receivable'),
            ('reconciled', '=', False),
            ('amount_residual', '>', 0),
        ], ['partner_id', 'date_maturity:day', 'date:day'], ['amount_residual:sum'])
        for customer, due_date, date, amount in groups:
            # قيد إغلاق وردية الكاشير ليس له موعد سداد، فموعده تاريخه.
            days_late = (today - (due_date or date)).days
            age = next(age for age, max_days in AGES.items() if days_late <= max_days)
            amounts[customer.id][age] += amount
        return amounts

    def _split_by_age(self, invoiced, open_invoices, currency):
        """يوزع "فواتير لم تُدفع" على أعمارها، فمجموع الخانات يساويها.
        ما دفعه العميل أو أرجعه ولم يُربط بفاتورة يُخصم من الأقدم، لذلك نملأ الخانات من الأحدث حتى ينتهي الدين.
        ولو كان للعميل رصيد عندنا، يظهر بالسالب في أول خانة.
        """
        split = {}
        for age in AGES:
            split[age] = currency.round(min(open_invoices[age], invoiced))
            invoiced -= split[age]
        return split

    def action_open_customer_statement(self):
        # رقم السطر هو رقم العميل، فلا نحسب ديون الكل من جديد لنعرفه.
        return self.env['res.partner'].browse(self.id).action_open_customer_statement()

    def action_print(self):
        """يطبع العملاء المحددين، أو كل ما في الشاشة حسب الفلتر الحالي."""
        # نبحث من جديد: قد يكون عميل سدّد دينه بعد فتح الشاشة.
        debts = self.search([('id', 'in', self.ids)] if self else self.env.context.get('active_domain', []))
        if not debts:
            raise UserError('لا يوجد عميل عليه دين في هذه القائمة.')
        return self.env.ref('wholesale_trade.action_report_customer_debt').report_action(debts)
