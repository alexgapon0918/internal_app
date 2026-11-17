import re
import locale

locale.setlocale(locale.LC_ALL, "")


def humanize_key(key: str) -> str:
    """
    Converts keys like 'ownerName' or 'loan_type_code' into 'Owner Name' or 'Loan Type Code'.
    """
    key = key.replace("_", " ")
    key = re.sub(r"(?<!^)(?=[A-Z])", " ", key)
    return key.title()


def format_value(value):
    """
    Formats the value:
      - None becomes a placeholder (e.g. '—')
      - Booleans become Yes/No
      - Numbers are formatted (you can change this as needed)
      - Otherwise returns a string.
    """
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float)):
        try:
            # Here you could choose to format as currency if desired:
            # return locale.currency(value, grouping=True)
            return format(value, ",")
        except Exception:
            pass
    return str(value)


def process_data(data):
    """
    Recursively process any data (dict, list, scalar) into a structure like:
      - For dict: { "scalars": [ { "label": ..., "value": ... }, ... ],
                   "nested": { humanized_key: processed_subdata, ... } }
      - For list: a list of processed items.
    This function never skips a key—even if its value is empty.
    """
    if isinstance(data, list):
        processed_list = []
        for item in data:
            if isinstance(item, (dict, list)):
                processed_list.append(process_data(item))
            else:
                processed_list.append({"label": None, "value": format_value(item)})
        return processed_list

    elif isinstance(data, dict):
        result = {"scalars": [], "nested": {}}
        for k, v in data.items():
            label = humanize_key(k)
            if isinstance(v, (dict, list)):
                result["nested"][label] = process_data(v)
            else:
                result["scalars"].append({"label": label, "value": format_value(v)})
        return result

    else:
        return {"scalars": [{"label": None, "value": format_value(data)}], "nested": {}}
