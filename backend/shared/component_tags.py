"""One vocabulary for extraction, catalog filters and reader-created method cards."""
import re
import unicodedata


ACTIVATION = (r"\b(?:Gaussian Error Linear Units?|GELUs?|ReLUs?|ELUs?|SiLUs?|Swish|"
              r"activation functions?)\b|激活函数|高斯误差线性单元")
REGULARIZATION = (r"\b(?:(?:stochastic |adaptive )?regulari[sz](?:ers?|ation)|"
                  r"(?:adaptive )?dropout|zoneout|weight decay)\b|正则化|随机失活|权重衰减")
_PROTOCOL = re.compile(r"\b(?:protocols?|evaluation|benchmarks?|ablation|comparison|results?|"
                       r"robustness|experiments?|tests?)\b|评测|评估|基准|消融|对比|实验|测试|结果", re.I)


def extracted_tags(name, canonical, tags):
    """Correct the old protocol fallback only for clearly named mechanisms."""
    if "评价与验证" not in tags:
        return tags
    names = unicodedata.normalize("NFKC", f"{name} {canonical}")
    if _PROTOCOL.search(names):
        return tags
    if re.search(REGULARIZATION, names, re.I):
        kind = "正则化"
    elif re.search(ACTIVATION, names, re.I):
        kind = "激活函数"
    else:
        return tags
    return list(dict.fromkeys(kind if tag == "评价与验证" else tag for tag in tags))
