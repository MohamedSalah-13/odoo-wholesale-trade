from odoo import api, fields, models
from odoo.exceptions import ValidationError


class CustomerStatement(models.TransientModel):
    """TransientModel: جدول مؤقت لشاشات الأسئلة، وأودو يحذف سجلاته تلقائيًا."""

    _name = 'wholesale.customer.statement'
    _description = 'كشف حساب عميل'

    partner_id = fields.Many2one(
        'res.partner', 'العميل', required=True, domain=[('parent_id', '=', False)])
    date_from = fields.Date(
        'من تاريخ', required=True,
        default=lambda self: fields.Date.context_today(self).replace(month=1, day=1))
    date_to = fields.Date('إلى تاريخ', required=True, default=fields.Date.context_today)
    company_id = fields.Many2one(
        'res.company', 'الشركة', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one(related='company_id.currency_id')

    @api.constrains('date_from', 'date_to')
    def _check_dates(self):
        for statement in self:
            if statement.date_from > statement.date_to:
                raise ValidationError('تاريخ البداية يجب أن يكون قبل تاريخ النهاية.')

    def action_print(self):
        self.ensure_one()
        return self.env.ref('wholesale_trade.action_report_customer_statement').report_action(self)

    def _get_statement(self):
        """الرصيد الموجب معناه أن العميل عليه فلوس، والسالب أن له فلوسًا عندنا."""
        self.ensure_one()
        self.partner_id.check_access('read')
        # sudo: مدير المبيعات قد لا يملك صلاحية الحسابات. من يفتح الكشف محدد في ملف الصلاحيات.
        MoveLine = self.env['account.move.line'].sudo()
        domain = [
            ('partner_id', 'child_of', self.partner_id.commercial_partner_id.id),
            ('account_id.account_type', '=', 'asset_receivable'),
            ('parent_state', '=', 'posted'),
            ('company_id', '=', self.company_id.id),
        ]
        [(opening,)] = MoveLine._read_group(
            domain + [('date', '<', self.date_from)], aggregates=['balance:sum'])
        opening = balance = opening or 0.0

        rows = []
        # move_id.id: بترتيب التسجيل، فلا يظهر مرتجع اليوم قبل فاتورته.
        lines = MoveLine.search(
            domain + [('date', '>=', self.date_from), ('date', '<=', self.date_to)], order='date, move_id.id, id')
        # الفاتورة المقسطة لها أكثر من سطر، فنجمعها في صف واحد.
        for move, move_lines in lines.grouped('move_id').items():
            debit, credit = sum(move_lines.mapped('debit')), sum(move_lines.mapped('credit'))
            balance += debit - credit
            rows.append({
                'date': move.date,
                'name': move.name,
                'label': self._get_move_label(move, credit > debit),
                'debit': debit,
                'credit': credit,
                'balance': balance,
            })
        return {
            'opening': opening,
            'rows': rows,
            'debit': sum(row['debit'] for row in rows),
            'credit': sum(row['credit'] for row in rows),
            'closing': balance,
        }

    @api.model
    def _get_move_label(self, move, is_credit):
        if move.origin_payment_id:
            return 'سداد من العميل' if is_credit else 'مبلغ مردود للعميل'
        return {
            'out_invoice': 'فاتورة مبيعات',
            'out_refund': 'مرتجع مبيعات',
        }.get(move.move_type, 'قيد')
