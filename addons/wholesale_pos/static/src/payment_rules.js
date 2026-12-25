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
};

// خصم أضافه أودو بنفسه من pos_discount أو pos_loyalty، لو رُكّب أحدهما.
const isProgramDiscount = (line) => line.isGlobalDiscountLine() || line.is_reward_line;
const getNetPrice = (line) => line.price_unit * (1 - line.getDiscount() / 100);
const isGoods = (line) => line.product_id.type === "consu";
// تكلفة الكومبو هي تكلفة أصنافه، ولكل صنف سطر.
const getCost = (line) => (line.product_id.type === "combo" ? 0 : line.product_id.standard_price);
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
        const losses = this.order.lines.map((line) => [this._getLossKind(line), line]);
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
            return false; // مرتجع من إيصال قديم: بسعره يوم البيع
        }
        // الخدمة لا ترجع للمحل، فالكمية السالبة منها خصم.
        const limit = total((piece) => (isGoods(piece) ? this._getReturnPrice(piece) : 0));
        const kind = pieces.some(isGoods) ? "returned" : "discount";
        return isMore(total(getNetPrice), limit) && kind;
    },

    // أعلى سعر نقبل به قطعة راجعة: سعر العميل، أو أقل سعر بيعت به في الطلب نفسه. وقرش للتقريب.
    _getReturnPrice(line) {
        const sold = this.order.lines.filter(
            (other) => other.qty > 0 && other.product_id.id === line.product_id.id
        );
        const prices = [getCustomerPrice(line, Math.abs(line.qty)), ...sold.map(getNetPrice)];
        return Math.min(...prices) + this.pos.currency.rounding;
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
