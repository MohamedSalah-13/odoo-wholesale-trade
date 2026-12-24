from odoo import models
from odoo.exceptions import UserError


class PosConfig(models.Model):
    _inherit = 'pos.config'

    def _check_before_creating_new_session(self):
        """عند إغلاق الوردية ينقل أودو البيع الآجل من حساب الكاشير إلى حساب العميل. لو كانا حسابًا واحدًا
        لا ينقل شيئًا، فيختفي دين العميل. لا يحدث مع الحسابات الجاهزة لمصر، لكن نتأكد قبل أول بيع.
        """
        result = super()._check_before_creating_new_session()
        company = self.company_id
        pos_account = self.default_partner_id.with_company(company).property_account_receivable_id
        if pos_account == company.receivable_account_id:
            raise UserError(
                'حساب مدينين الكاشير هو نفسه حساب العملاء (%s)، فلن يُسجَّل البيع الآجل على العملاء. '
                'اطلب من المحاسب تحديد حساب مستقل لنقطة البيع.' % pos_account.display_name)
        return result
