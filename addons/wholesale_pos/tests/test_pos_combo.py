from odoo.fields import Command
from odoo.tests import tagged

from .common import WholesalePosCommon

SOLD = 'أصناف سعرها أقل من التكلفة: %s'
RETURNED = 'أصناف راجعة بسعر أعلى من سعر بيعها للعميل: %s'
DISCOUNT = 'خصم يحتاج موافقة المدير: %s'


@tagged('post_install', '-at_install')
class TestPosCombo(WholesalePosCommon):
    """الكومبو: عدة أصناف بسعر واحد، يوزّعه أودو على أصنافه بنسبة أسعارها وليس بنسبة تكلفتها.
    هنا زيت (التكلفة 70، القطاعي 100، الجملة 80) وسكر (التكلفة 30، القطاعي 50، الجملة 40).
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sugar = cls._product(
            'سكر 1 كيلو', list_price=50, half_wholesale_price=45, wholesale_price=40, standard_price=30,
            available_in_pos=True)
        cls.delivery = cls.env['product.product'].create({
            'name': 'توصيل', 'type': 'service', 'list_price': 50, 'available_in_pos': True,
            'taxes_id': [Command.clear()]})
        cls.combo = cls._combo('عرض رمضان', 120, cls.product, cls.sugar)

    def _sell_items(self, *items, partner=None, **options):
        """بيعة نقدية. items: (الصنف، الكمية، السعر). والكومبو مكان سعره أصنافه: [(الصنف، كميته في الكومبو، سعره)]."""
        lines, combos = [], {}
        for product, qty, price in items:
            pieces = price if isinstance(price, list) else []
            combo_index = len(lines)
            lines.append((product, qty, 0 if pieces else price, False))
            for piece, piece_qty, piece_price in pieces:
                combos[len(lines)] = combo_index
                lines.append((piece, piece_qty * qty, piece_price, False))
        return self._sell_lines(partner or self.retail, self.cash, lines, combos=combos, **options)

    def _note(self, *items, **options):
        """نص الملاحظة على البيعة، أو False."""
        return self._notes(self._sell_items(*items, **options)).body or False

    def _pieces(self, oil_price, sugar_price):
        return [(self.product, 1, oil_price), (self.sugar, 1, sugar_price)]

    def test_the_whole_combo_is_compared_with_its_cost(self):
        """بيع بـ 104 وتكلفته 100: ربح، مع أن نصيب الزيت 69.33 أقل من تكلفته. وبـ 99 خسارة."""
        self.assertFalse(self._note((self.combo, 1, self._pieces(69.33, 34.67))))
        self.assertFalse(self._note((self.combo, 1, self._pieces(66.67, 33.33))))    # بالتكلفة بالضبط
        note = self._note((self.combo, 1, self._pieces(66, 33)))
        self.assertIn(SOLD % 'عرض رمضان', note)
        self.assertNotIn('زيت', note)

    def test_other_lines_do_not_hide_the_loss(self):
        """زيت بربح 30 بجانب كومبو خسارته 1."""
        self.assertIn(SOLD % 'عرض رمضان', self._note((self.product, 1, 100), (self.combo, 1, self._pieces(66, 33))))

    def test_many_combos_and_many_pieces(self):
        """زيت و3 سكر: التكلفة 160."""
        for qty in (1, 2, 7):
            with self.subTest(qty=qty):
                pieces = [(self.product, 1, 64), (self.sugar, 3, 32)]                # 160
                self.assertFalse(self._note((self.combo, qty, pieces)))
                pieces = [(self.product, 1, 64), (self.sugar, 3, 31.9)]              # 159.7
                self.assertIn(SOLD % 'عرض رمضان', self._note((self.combo, qty, pieces)))

    def test_vat_included(self):
        """السعر 114 شامل 14% ضريبة = 100 قبلها. لكن كل صنف وحده 33.33، والمجموع 99.99."""
        self.product.taxes_id = self._tax('ق.م 14% شاملة', 14, included=True)
        rice = self._product('أرز 1 كيلو', standard_price=30, available_in_pos=True)
        self.product.standard_price = 40
        goods = [self.product, self.sugar, rice]
        self.assertFalse(self._note((self.combo, 1, [(product, 1, 38) for product in goods])))
        # 113.70 أعلى من التكلفة، والضريبة ليست ربحًا: 99.72 قبلها.
        self.assertIn(SOLD % 'عرض رمضان', self._note((self.combo, 1, [(product, 1, 37.9) for product in goods])))

    def test_old_cost_of_the_combo_itself(self):
        """صنف عادي له تكلفة، ثم حوّله صاحبه إلى كومبو: تكلفته الآن تكلفة أصنافه فقط."""
        self.combo.standard_price = 500
        self.assertFalse(self._note((self.combo, 1, self._pieces(80, 40))))

    def test_combo_taken_back_without_a_receipt(self):
        """يرجع بسعر أصنافه لهذا العميل على الأكثر: القطاعي 150، والجملة 120."""
        for partner, oil, sugar in ((self.retail, 100, 50), (self.half, 90, 45), (self.wholesale, 80, 40)):
            with self.subTest(partner=partner.name):
                # السعر موزّع بشكل آخر، والمجموع هو المهم.
                self.assertFalse(self._note((self.combo, -2, self._pieces(oil - 10, sugar + 10)), partner=partner))
                note = self._note((self.combo, -2, self._pieces(oil, sugar + 1)), partner=partner)
                self.assertIn(RETURNED % 'عرض رمضان', note)

    def test_piece_taken_back_from_a_cheap_combo(self):
        """باع الكومبو بالتكلفة (100) وأخذ منه الزيت بـ 100: العميل أخذ السكر مجانًا."""
        cheap = (self.combo, 1, self._pieces(66.67, 33.33))
        self.assertIn(RETURNED % 'زيت 1 لتر', self._note(cheap, (self.product, -1, 100)))
        self.assertFalse(self._note(cheap, (self.product, -1, 66.67)))
        # والعكس: باع الزيت وحده بـ 70، وأخذه في كومبو نصيب الزيت فيه 80.
        self.assertIn(RETURNED % 'عرض رمضان', self._note(
            (self.product, 1, 70), (self.combo, -1, self._pieces(80, 50))))

    def test_refund_of_an_old_combo(self):
        """مرتجع من إيصال قديم: بسعره يوم البيع، ولو نزلت الأسعار بعدها."""
        sale = self._sell_items((self.combo, 1, self._pieces(80, 40)))
        self.product.list_price = self.sugar.list_price = 10
        refund = self._sell_items((self.combo, -1, self._pieces(80, 40)), refund_of=sale)
        self.assertEqual(refund.lines.refunded_orderline_id, sale.lines)
        self.assertFalse(self._notes(refund))

    def test_combo_with_a_service(self):
        """التوصيل بلا تكلفة عند البيع. ولا يرجع للمحل، فلا يُردّ إلا ثمن الزيت."""
        with_delivery = self._combo('زيت مع التوصيل', 120, self.product, self.delivery)
        self.assertFalse(self._note((with_delivery, 1, [(self.product, 1, 47), (self.delivery, 1, 23)])))    # 70
        self.assertFalse(self._note((with_delivery, -1, [(self.product, 1, 80), (self.delivery, 1, 20)])))   # 100
        self.assertIn(RETURNED % 'زيت مع التوصيل', self._note(
            (with_delivery, -1, [(self.product, 1, 80), (self.delivery, 1, 40)])))
        services = self._combo('توصيل فقط', 50, self.delivery)
        self.assertIn(DISCOUNT % 'توصيل فقط', self._note((services, -1, [(self.delivery, 1, 50)])))
