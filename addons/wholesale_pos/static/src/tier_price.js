// أسعار الجملة داخل شاشة الكاشير.
// patch هي طريقة الوراثة في JavaScript عند أودو: نعدّل الكلاس الأصلي دون لمس ملفه.

import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import { PosOrderline } from "@point_of_sale/app/models/pos_order_line";
import { ProductTemplateAccounting } from "@point_of_sale/app/models/accounting/product_template_accounting";

const TIER_PRICE_FIELD = {
    half_wholesale: "half_wholesale_price",
    wholesale: "wholesale_price",
};

// دالة السعر الأصلية تعرف الصنف ولا تعرف العميل، فنحتفظ هنا بالطلب الذي نحسب له.
let orderBeingPriced = null;
let getOpenOrder = () => null;

function priceFor(order, compute) {
    const previous = orderBeingPriced;
    orderBeingPriced = order;
    try {
        return compute();
    } finally {
        orderBeingPriced = previous;
    }
}

// سعر البرنامج لعميل الطلب، حتى لو كتب الكاشير في السطر سعرًا آخر بيده.
export function getCustomerPrice(line, quantity) {
    const { order_id: order, product_id: product } = line;
    return priceFor(order, () =>
        product.product_tmpl_id.getPrice(
            order.pricelist_id,
            quantity,
            line.getPriceExtra(),
            false,
            product
        )
    );
}

function getTierPrice(product) {
    const order = orderBeingPriced || getOpenOrder();
    const field = TIER_PRICE_FIELD[order?.partner_id?.price_tier];
    return (field && product[field]) || 0;
}

patch(PosStore.prototype, {
    async setup() {
        getOpenOrder = () => this.models && this.getOrder();
        return await super.setup(...arguments);
    },
});

patch(ProductTemplateAccounting.prototype, {
    getPrice(pricelist, quantity, price_extra = 0, recurring = false, variant = false) {
        // recurring: حساب داخلي لقوائم الأسعار المتداخلة يحتاج السعر الأصلي.
        // أودو يستدعيها على الصنف نفسه أو على أحد أشكاله (variant)، وأسعار الجملة على الصنف.
        const tierPrice =
            !recurring && getTierPrice(variant.product_tmpl_id || this.product_tmpl_id || this);
        // نستدعي الأصلية دائمًا: مع الأصناف ذات رقم التشغيلة (Lot) تحدد هي السطور التي سيُعاد تسعيرها.
        const price = super.getPrice(...arguments);
        return tierPrice || price;
    },
});

patch(PosOrder.prototype, {
    // أودو يستدعيها عند اختيار العميل أو تغييره، فيُعاد تسعير كل السطور.
    // السعر الذي كتبه الكاشير بيده لا يتغير.
    setPricelist() {
        return priceFor(this, () => super.setPricelist(...arguments));
    },

    updatePricelistAndFiscalPosition() {
        super.updatePricelistAndFiscalPosition(...arguments);
        // نوع الطلب (مثل "توصيل") الذي له قائمة أسعار خاصة: أودو لا يعيد التسعير عند تغيير العميل.
        if (this.config.use_presets && this.preset_id?.pricelist_id) {
            this.setPricelist(this.pricelist_id);
        }
    },
});

patch(PosOrderline.prototype, {
    recomputeUnitPrice() {
        return priceFor(this.order_id, () => super.recomputeUnitPrice(...arguments));
    },
});
