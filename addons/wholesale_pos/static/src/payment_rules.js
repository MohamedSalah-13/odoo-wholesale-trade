// قواعد البيع قبل إتمام الدفع: لا بيع تحت التكلفة، ولا بيع آجل فوق حد الائتمان.
// الكاشير يُمنع، ومدير نقطة البيع يُسأل ثم يُسجَّل قراره في الطلب.

import { patch } from "@web/core/utils/patch";
import { floatIsZero } from "@web/core/utils/numbers";
import { ConnectionLostError } from "@web/core/network/rpc";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { ask } from "@point_of_sale/app/utils/make_awaitable_dialog";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { getCustomerPrice } from "@wholesale_pos/tier_price";

// نوع الخسارة ← نص المشكلة، كما في LOSS_PROBLEMS على السيرفر.
const LOSS_PROBLEMS = {
    sold: "أصناف سعرها أقل من التكلفة: ",
    returned: "أصناف راجعة بسعر أعلى من سعر بيعها للعميل: ",
    discount: "خصم يحتاج موافقة المدير: ",
    refunded: "أصناف راجعة بأكثر مما دفعه العميل بعد خصم الإيصال: ",
};

// خصم أضافه أودو بنفسه من pos_discount أو pos_loyalty، لو رُكّب أحدهما.
const isProgramDiscount = (line) => line.isGlobalDiscountLine() || line.is_reward_line;
const getNetPrice = (line) => line.price_unit * (1 - line.getDiscount() / 100);
const isGoods = (line) => line.product_id.type === "consu";
// تكلفة الكومبو هي تكلفة أصنافه، ولكل صنف سطر.
const getCost = (line) => (line.product_id.type === "combo" ? 0 : line.product_id.standard_price);
// قيمة سطر محفوظ أو معروض بإشارته: المرتجع والخصم بالسالب. أودو يكتب قيم طلب المرتجع موجبة.
const withSign = (line, amount) => Math.abs(amount) * (line.qty * line.price_unit < 0 ? -1 : 1);
const getPaid = (line) => withSign(line, line.price_subtotal_incl);
// قيمة سطر في الطلب المفتوح الآن. أودو يكتب price_subtotal_incl عند الحفظ فقط.
const getAmount = (line) => withSign(line, line.priceIncl);
const sum = (numbers) => numbers.reduce((total, number) => total + number, 0);
// أمر البيع قد لا يكون محمَّلًا مع إيصال قديم، ويبقى رقمه.
const getSaleOrderId = (line) => line.sale_order_origin_id?.id || line.raw.sale_order_origin_id;
const isManager = (pos) => pos.accessRight.cashier?._role === "manager";

patch(PosStore.prototype, {
    // تعديل الدفع بعد التصديق للمدير فقط: أودو يرسل التعديل للسيرفر لاحقًا حتى لو رفضته قواعدنا.
    // والطلب الذي له فاتورة لا يُعدَّل، لأن أودو يتجاهل تعديله دون أن يخبر أحدًا.
    canEditPayment(order) {
        return super.canEditPayment(...arguments) && isManager(this) && !order.raw.account_move;
    },
});

patch(PaymentScreen.prototype, {
    onMounted() {
        const order = this.currentOrder;
        if (order?.finalized && !this.pos.canEditPayment(order)) {
            // زر الرجوع في المتصفح يفتح شاشة الدفع لطلب مدفوع، ولو أخفينا زر أودو نفسه.
            const { page, params } = this.pos.defaultPage;
            this.pos.navigate(page, params);
            return;
        }
        super.onMounted(...arguments);
    },
});

patch(OrderPaymentValidation.prototype, {
    setup({ pos, orderUuid }) {
        const order = pos.models["pos.order"].getBy("uuid", orderUuid);
        const paymentsBefore = new Set(order.payment_ids.map((payment) => payment.uuid));
        super.setup(...arguments);
        this.fastPayment = order.payment_ids.find((payment) => !paymentsBefore.has(payment.uuid));
    },

    async isOrderValid() {
        if (!(await super.isOrderValid(...arguments))) {
            return false;
        }
        const isAllowed = await this._checkWholesaleRules();
        if (!isAllowed && this.fastPayment && this.fastPayment.payment_status !== "done") {
            // "الدفع بضغطة واحدة" يضيف الدفعة قبل الفحص، ولو بقيت لحُسبت مع الدفعة التالية.
            // إلا دفعة إلكترونية (QR) وصلت فعلًا: تبقى حتى يقرر المدير، ولا يدفعها العميل مرتين.
            this.order.removePaymentline(this.fastPayment);
        }
        return isAllowed;
    },

    async _checkWholesaleRules() {
        const problems = [
            this._getLossProblem(),
            await this._getSaleOrdersProblem(),
            await this._getCreditProblem(),
        ].filter(Boolean);
        if (!problems.length) {
            return true;
        }
        const body = problems.join("\n");
        if (isManager(this.pos)) {
            return await ask(this.pos.dialog, {
                title: "موافقة المدير",
                body,
                confirmLabel: "متابعة البيع",
                cancelLabel: "رجوع",
            });
        }
        this.pos.dialog.add(AlertDialog, {
            title: "لا يمكن إتمام البيع",
            body: body + "\nاطلب من مدير نقطة البيع إتمامه.",
        });
        return false;
    },

    _getLossProblem() {
        const losses = [
            ...this.order.lines.map((line) => [this._getLossKind(line), line]),
            ...this._getLinesRefundedTooHigh().map((line) => [
                "refunded",
                line.combo_parent_id || line,
            ]),
        ];
        return Object.entries(LOSS_PROBLEMS)
            .map(([kind, text]) => {
                const lines = losses.filter(([lineKind]) => lineKind === kind);
                const names = new Set(lines.map(([, line]) => line.product_id.display_name));
                return names.size && text + [...names].join("، ");
            })
            .filter(Boolean)
            .join("\n");
    },

    // نوع الخسارة في سطر أضافه الكاشير بنفسه، أو false. القاعدة نفسها في pos_order_line.py على السيرفر.
    // الكومبو (عدة أصناف بسعر واحد): أودو يوزّع سعره على أصنافه دون النظر إلى تكلفة كل منها،
    // فنقارن المجموع مرة واحدة مع سطره الرئيسي.
    _getLossKind(line) {
        // أزرار الخصم الجاهزة: انظر الحدود في README. وسطور أوامر البيع يفحصها السيرفر.
        if (
            !line.qty ||
            line.combo_parent_id ||
            isProgramDiscount(line) ||
            line.sale_order_origin_id
        ) {
            return false;
        }
        const { rounding, decimal_places } = this.pos.currency;
        const pieces = [line, ...line.combo_line_ids];
        // المجموع لوحدة واحدة من السطر.
        const total = (getAmount) =>
            pieces.reduce((sum, piece) => sum + getAmount(piece) * (piece.qty / line.qty), 0);
        const isMore = (price, limit) =>
            price > limit && !floatIsZero(price - limit, decimal_places);
        if (line.qty > 0) {
            // سعر الوحدة بعد الخصم وقبل الضريبة.
            // أصناف الكومبو كل سعر منها مقرَّب وحده: نسمح بقرش لكل قطعة.
            const price = total(
                (piece) => piece.unitPrices.total_excluded + (piece.combo_parent_id ? rounding : 0)
            );
            return isMore(total(getCost), price) && "sold";
        }
        if (line.refunded_orderline_id) {
            return false; // يُقارَن بإيصاله، انظر _getLinesRefundedTooHigh
        }
        // الخدمة لا ترجع للمحل، فالكمية السالبة منها خصم.
        const limit = total((piece) => (isGoods(piece) ? this._getReturnPrice(piece) : 0));
        const kind = pieces.some(isGoods) ? "returned" : "discount";
        return isMore(total(getNetPrice), limit) && kind;
    },

    // السطور التي يأخذ العميل فيها أكثر مما دفعه في إيصاله القديم، بعد خصم الإيصال.
    // شاشة المرتجع تُرجع ما اختاره الكاشير فقط، فقد يُرجع الصنف وينسى سطر الخصم.
    // القاعدة نفسها في pos_order.py على السيرفر. وأودو يحمّل مع الإيصال كل ما رجع منه من قبل.
    _getLinesRefundedTooHigh() {
        const { rounding, decimal_places } = this.pos.currency;
        const refundLines = this.order.lines.filter((line) => line.refunded_orderline_id);
        const receipts = new Set(refundLines.map((line) => line.refunded_orderline_id.order_id));
        return [...receipts].flatMap((receipt) => {
            const shares = this._getPaidShares(receipt);
            const lines = refundLines.filter(
                (line) => line.refunded_orderline_id.order_id === receipt
            );
            const earlier = receipt.lines
                .flatMap((line) => line.refund_orderline_ids)
                .filter(
                    (line) =>
                        line.order_id !== this.order &&
                        !["draft", "cancel"].includes(line.order_id?.state)
                );
            const extras = lines.map((line) =>
                this._getRefundExtra(line, getAmount(line), shares)
            );
            const earlierExtras = earlier.map((line) =>
                this._getRefundExtra(line, getPaid(line), shares)
            );
            // خصم رجع من قبل بلا أصنافه يُحسب للعميل. أما خسارة قديمة فوافق عليها المدير ولا تتكرر.
            const total = sum(extras) + Math.min(sum(earlierExtras), 0);
            // قيمة كل سطر مقرَّبة وحدها، فنسمح بقرش لكل سطر.
            const allowed = rounding * (lines.length + earlier.length);
            const isTooHigh = total > allowed && !floatIsZero(total - allowed, decimal_places);
            return isTooHigh ? lines.filter((_line, index) => extras[index] > 0) : [];
        });
    },

    // سطر الإيصال ← ما دفعه العميل من سعره بعد الخصم. مثال: خصم 20% = 0.8.
    _getPaidShares(receipt) {
        const sold = receipt.lines.filter((line) => !this._isDeposit(line) && getPaid(line) > 0);
        const shares = new Map(sold.map((line) => [line, 1]));
        for (const discount of receipt.lines.filter((line) => this._isReceiptDiscount(line))) {
            // خصم أمر البيع لأصناف الأمر وحدها، وليس لما أضافه الكاشير معها.
            const orderId = getSaleOrderId(discount);
            const ofOrder = sold.filter((line) => orderId && getSaleOrderId(line) === orderId);
            const goods = ofOrder.length ? ofOrder : sold;
            const total = sum(goods.map(getPaid));
            for (const line of goods) {
                shares.set(line, shares.get(line) + getPaid(discount) / total);
            }
        }
        return shares;
    },

    // كم يأخذ العميل في هذا المرتجع فوق ما دفعه في الإيصال. سطر الخصم بالسالب، لأنه ينقص ما يأخذه.
    _getRefundExtra(line, amount, shares) {
        const sold = line.refunded_orderline_id;
        if (this._isReceiptDiscount(sold)) {
            return -amount;
        }
        const price = sold.qty ? getPaid(sold) / sold.qty : 0;
        const share = Math.max(shares.get(sold) ?? 1, 0);
        return Math.max(-amount - -line.qty * price * share, 0);
    },

    // من أمر البيع، أو خدمة بالسالب. أما بضاعة بكمية سالبة فأخذها المحل من العميل.
    _isReceiptDiscount(line, amount = getPaid(line)) {
        const isTakenBack = isGoods(line) && line.qty < 0;
        return (
            amount < 0 &&
            !isTakenBack &&
            !this._isDeposit(line) &&
            !isProgramDiscount(line)
        );
    },

    // عربون، أو خصمه من باقي الأمر: دفعه العميل من قبل، فليس خصمًا.
    _isDeposit(line) {
        return line.product_id.id === this.pos.config.down_payment_product_id?.id;
    },

    // أعلى سعر نقبل به قطعة راجعة: سعر العميل، أو أقل سعر بيعت به في الطلب نفسه بعد خصمه. وقرش للتقريب.
    _getReturnPrice(line) {
        const sold = this.order.lines.filter(
            (other) => other.qty > 0 && other.product_id.id === line.product_id.id
        );
        const prices = sold.map((other) => this._getPriceAfterDiscounts(other));
        prices.push(getCustomerPrice(line, Math.abs(line.qty)));
        return Math.min(...prices) + this.pos.currency.rounding;
    },

    // سعر قطعة بيعت، بعد نصيبها من سطور الخصم في الطلب نفسه. مثال: 100 وخصم 20% = 80.
    // خصم أمر البيع لأصنافه وحدها، وهو محسوب على الجديد ناقص الراجع المكتوب في الأمر.
    // أما ما أرجعه الكاشير بنفسه فلا يغيّر نصيب غيره. القاعدة نفسها في pos_order_line.py على السيرفر.
    _getPriceAfterDiscounts(line) {
        const lines = this.order.lines.filter((other) => !this._isDeposit(other));
        const isDiscount = (other) => this._isReceiptDiscount(other, getAmount(other));
        const goods = lines.filter(
            (other) =>
                !isDiscount(other) &&
                (other.qty > 0 || other.sale_order_line_id?.product_uom_qty < 0)
        );
        let share = 1;
        for (const discount of lines.filter(isDiscount)) {
            const orderId = getSaleOrderId(discount);
            const discounted = goods.filter(
                (other) => !orderId || getSaleOrderId(other) === orderId
            );
            const total = sum(discounted.map(getAmount));
            if (discounted.includes(line) && this.pos.currency.isPositive(total)) {
                share += getAmount(discount) / total;
            }
        }
        return getNetPrice(line) * Math.max(share, 0);
    },

    // الرصيد وعروض الأسعار تتغير من أكثر من جهاز، لذلك نسأل السيرفر ولا نعتمد على نسخة المتصفح.
    async _askServer(model, method, args, offlineProblem) {
        try {
            return await this.pos.data.call(model, method, args);
        } catch (error) {
            if (error instanceof ConnectionLostError) {
                return offlineProblem;
            }
            throw error;
        }
    },

    // السيرفر يعرف ما وافق عليه مدير المبيعات، وخصم الطلب، وأصناف عرض السعر الذي دُفع منه عربون فقط.
    async _getSaleOrdersProblem() {
        const lines = this.order.lines.filter((line) => line.sale_order_origin_id);
        if (!lines.length) {
            return false;
        }
        return await this._askServer(
            "sale.order",
            "get_pos_below_cost_problem",
            [
                [...new Set(lines.map((line) => line.sale_order_origin_id.id))],
                lines
                    .filter((line) => line.sale_order_line_id && !line.refunded_orderline_id)
                    .map((line) => [line.sale_order_line_id.id, line.qty, line.priceExcl]),
                this.order.uuid,
                // ما باعه الكاشير بيده بجانب الأمر: الراجع في الأمر لا يرجع بأعلى منه.
                this.order.lines
                    .filter((line) => line.qty > 0 && !line.sale_order_origin_id)
                    .map((line) => [line.product_id.id, line.qty, line.priceExcl]),
            ],
            "لا يوجد اتصال بالسيرفر، فلا يمكن التأكد من أسعار أمر البيع."
        );
    },

    async _getCreditProblem() {
        const amount = this.order.payment_ids
            .filter((payment) => payment.payment_method_id.type === "pay_later")
            .reduce((total, payment) => total + payment.amount, 0);
        const partner = this.order.getPartner();
        const settledLines = this.order.lines.filter((line) => line.sale_order_origin_id);
        // عرض السعر يتأكد كله بعد الدفع، وما بقي منه يصبح دينًا على صاحبه.
        const hasQuotation = settledLines.some((line) =>
            ["draft", "sent"].includes(line.sale_order_origin_id.state)
        );
        if (amount <= 0 && !hasQuotation) {
            return false;
        }
        return await this._askServer(
            "res.partner",
            "get_pos_credit_problem",
            [
                partner ? [partner.id] : [],
                amount,
                this.pos.config.id,
                settledLines.map((line) => [
                    line.sale_order_origin_id.id,
                    line.sale_order_line_id?.id || false,
                    line.qty,
                    line.priceIncl,
                ]),
                this.order.uuid,
            ],
            "لا يوجد اتصال بالسيرفر، فلا يمكن التأكد من حد ائتمان العميل."
        );
    },
});
