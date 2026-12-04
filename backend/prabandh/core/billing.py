from pymongo import ReturnDocument

from . import mongo

def gst_inside(amount_paise, rate):
    divisor = 100 + rate
    return ( 2 * amount_paise * rate + divisor) // (2 * divisor)

def line_amounts(unit_price_paise, quantity, gst_rate):
    line_total = unit_price_paise * quantity
    gst = gst_inside(line_total, gst_rate)
    cgst = gst // 2
    return {
        "line_total": line_total,
        "gst": gst,
        "taxable": line_total - gst,
        "cgst": cgst,
        "sgst": gst - cgst,
    }


def invoice_totals(lines):
    return {
        "total": sum(l["line_total"] for l in lines),
        "gst_total": sum(l["gst"] for l in lines),
        "taxable_total": sum(l["taxable"] for l in lines),
    }
    
    
def next_invoice_number(tenant):
    counter = mongo.get_db().counters.find_one_and_update(
        {"_id": f"invoice: {tenant['_id']}"},
        {"$inc": {"seq": 1}},
        upsert = True,
        return_document=ReturnDocument.AFTER,
    )
    return f"INV-{counter['seq']:06d}"