/** @odoo-module **/
// أسعار الجملة داخل شاشة الكاشير.
// patch هي طريقة الوراثة في JavaScript عند أودو: نعدّل الكلاس الأصلي دون لمس ملفه.

import { patch } from "@web/core/utils/patch";
import { PosStore } from "@point_of_sale/app/store/pos_store";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import { PosOrderline } from "@point_of_sale/app/models/pos_order_line";
import { ProductProduct } from "@point_of_sale/app/models/product_product";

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

function getTierPrice(product) {
    const order = orderBeingPriced || getOpenOrder();
    const field = TIER_PRICE_FIELD[order?.partner_id?.price_tier];
    return (field && product[field]) || 0;
}

patch(PosStore.prototype, {
    async setup() {
        getOpenOrder = () => this.models && this.get_order();
        return await super.setup(...arguments);
    },
});

patch(ProductProduct.prototype, {
    get_price(pricelist, quantity, price_extra = 0, recurring = false, list_price = false) {
        // recurring و list_price: حسابات داخلية لقوائم الأسعار تحتاج السعر الأصلي.
        const tierPrice = !recurring && !list_price && getTierPrice(this);
        return tierPrice || super.get_price(...arguments);
    },
});

patch(PosOrder.prototype, {
    // أودو يستدعيها عند اختيار العميل أو تغييره، فيُعاد تسعير كل السطور.
    // السعر الذي كتبه الكاشير بيده لا يتغير.
    set_pricelist() {
        return priceFor(this, () => super.set_pricelist(...arguments));
    },
});

patch(PosOrderline.prototype, {
    set_quantity() {
        return priceFor(this.order_id, () => super.set_quantity(...arguments));
    },
});
