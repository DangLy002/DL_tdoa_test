"""Hardware-free validation of GET evidence and exact FFF3/FFF4 service data bytes."""
STS_LENGTHS = {"VendorId": 2, "StaticStsIv": 6}


def _extract_uwb_config_tlvs(service_packets):
    """Reassemble FiRa BLE OOB Service Data packets (UUID 0xFFF3/0xFFF4) and parse UWB Config TLVs."""
    stream = bytearray()
    for pkt in service_packets:
        if len(pkt) < 4 or pkt[:2] not in (bytes.fromhex("f3 ff"), bytes.fromhex("f4 ff")):
            raise ValueError("OOB: unexpected Service Data UUID (expected 0xFFF3 or 0xFFF4)")
        payload = pkt[2:]
        if (payload[0] & 0xF0) == 0xF0:
            payload = payload[1:]
        stream.extend(payload)
    if not stream:
        raise ValueError("OOB: empty payload")
    header = stream[0]
    sub_type = (header & 0xF0) >> 4
    sub_len = header & 0x0F
    pos = 1
    if sub_type != 0x05:
        raise ValueError(f"OOB: unexpected sub-element type 0x{sub_type:x}")
    if sub_len == 0x0F:
        ext_len = 0x0F
        while pos < len(stream):
            b = stream[pos]
            pos += 1
            ext_len += b
            if b != 0xFF:
                break
        sub_len = ext_len
    if pos + sub_len > len(stream) or sub_len < 2:
        raise ValueError("OOB: truncated UWB Configuration sub-element")
    if stream[pos : pos + 2] != bytes.fromhex("02 00"):
        raise ValueError("OOB: unexpected Profile/Config ID (expected 02 00)")
    tlvs = {}
    cursor = pos + 2
    end = pos + sub_len
    while cursor + 2 <= end:
        tag = stream[cursor]
        tlen = stream[cursor + 1]
        cursor += 2
        if cursor + tlen > end:
            raise ValueError(f"OOB: truncated TLV 0x{tag:02x}")
        tlvs[tag] = bytes(stream[cursor : cursor + tlen])
        cursor += tlen
    return tlvs


def verify(report, service_data=None):
    if report.get("ok") is not True or report.get("status", {}).get("name") != "Ok":
        raise ValueError("GET unverified: " + report.get("error", "missing/failed status"))
    fields = report.get("fields", [])
    result = {}
    for name, length in STS_LENGTHS.items():
        matches = [field for field in fields if field.get("name") == name]
        if len(matches) != 1:
            raise ValueError(name + ": missing/duplicate GET field")
        field = matches[0]
        try:
            requested = bytes.fromhex(field["requested_raw_hex"])
            returned = bytes.fromhex(field["returned_raw_hex"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(name + ": missing/invalid GET bytes") from exc
        if len(returned) != length or returned != requested or field.get("difference") is not None:
            raise ValueError(name + ": GET mismatch")
        result[name] = returned
    if service_data is not None:
        if isinstance(service_data, (bytes, bytearray)):
            # Exact layout built and emitted by advertise_dltdoa_oob.build (UUID included).
            if len(service_data) == 29:
                if service_data[:9] != bytes.fromhex("f3 ff f0 5f 09 02 00 06 02") or service_data[11:13] != bytes.fromhex("27 02") or service_data[15:17] != bytes.fromhex("28 06") or service_data[23:25] != bytes.fromhex("9f 04"):
                    raise ValueError("OOB: unexpected service-data layout")
                if service_data[13:15] != result["VendorId"] or service_data[17:23] != result["StaticStsIv"]:
                    raise ValueError("OOB STS bytes differ from A GET")
                return result
            packets = [bytes(service_data)]
        else:
            packets = [bytes(p) for p in service_data]
        tlvs = _extract_uwb_config_tlvs(packets)
        if tlvs.get(0x27) != result["VendorId"] or tlvs.get(0x28) != result["StaticStsIv"]:
            raise ValueError("OOB STS bytes differ from A GET")
    return result
