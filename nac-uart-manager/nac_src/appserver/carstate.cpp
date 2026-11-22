// The car state from the NAC's own CAN frames, with the bridge's code: its
// AEE2010 handlers (Parse() is the inverse of the Generate() the bridge uses to
// feed the NAC), its CarState and its carstate.json field table
// (Helpers/CarStateFields.hpp). See carstate.h.
//
// Which fields a CAN ID writes is found at start, not listed by hand: test
// frames are parsed into two states (all fields 0, and all settable fields set
// to a pattern), and a field that changes in either is written by that ID.
// A field has a value once a writer has been received (or a bridge reply gave
// one). The VUC passes most IDs on only when they change, so a value only from
// the three periodic IDs (0x0E6, 0x0F6, 0x120) is dropped when those stop
// (CAN silent: ignition off, cable out); the others keep their last value.
#include "carstate.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <mutex>
#include <string>
#include <tuple>

#include "Helpers/CarState.hpp"
#include "Helpers/CarStateFields.hpp"
#include "Helpers/MessageHandlerTupleTemplates.hpp"
#include "Protocol/AEE2010/Handlers/AAS/MessageHandler_0E1_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_036_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_0B6_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_0E6_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_0F6_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_10B_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_120_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_126_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_128_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_161_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_168_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_1A1_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_221_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_227_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_228_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_236_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_261_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_276_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_2A1_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_2B6_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_2E1_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_336_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_350_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_3B6_2010.hpp"
#include "Protocol/AEE2010/Handlers/BSI/MessageHandler_3E7_2010.hpp"

namespace
{
    using Handlers = std::tuple<
        MessageHandler_036_2010, MessageHandler_0B6_2010, MessageHandler_0E1_2010, MessageHandler_0E6_2010,
        MessageHandler_0F6_2010, MessageHandler_10B_2010, MessageHandler_120_2010, MessageHandler_126_2010,
        MessageHandler_128_2010, MessageHandler_161_2010, MessageHandler_168_2010, MessageHandler_1A1_2010,
        MessageHandler_221_2010, MessageHandler_227_2010, MessageHandler_228_2010, MessageHandler_236_2010,
        MessageHandler_261_2010, MessageHandler_276_2010, MessageHandler_2A1_2010, MessageHandler_2B6_2010,
        MessageHandler_2E1_2010, MessageHandler_336_2010, MessageHandler_350_2010, MessageHandler_3B6_2010,
        MessageHandler_3E7_2010>;

    constexpr uint32_t IDS[] = {0x036, 0x0B6, 0x0E1, 0x0E6, 0x0F6, 0x10B, 0x120, 0x126, 0x128, 0x161,
                                0x168, 0x1A1, 0x221, 0x227, 0x228, 0x236, 0x261, 0x276, 0x2A1, 0x2B6,
                                0x2E1, 0x336, 0x350, 0x3B6, 0x3E7};
    constexpr int NIDS = sizeof(IDS) / sizeof(IDS[0]);
    constexpr size_t NFIELDS = sizeof(CarStateFields::FIELDS) / sizeof(CarStateFields::FIELDS[0]);
    constexpr uint32_t PERIODIC_STALE_MS = 5000;

    bool IsPeriodic(uint32_t id) { return id == 0x0E6 || id == 0x0F6 || id == 0x120; }

    int IdIndex(uint32_t id)
    {
        for (int i = 0; i < NIDS; i++)
        {
            if (IDS[i] == id)
            {
                return i;
            }
        }
        return -1;
    }

    std::mutex lock;
    CarState* state;          // allocated in carstate_init (CarState is large)
    Handlers* handlers;
    uint32_t writers[NFIELDS];  // bit i: IDS[i] writes this field
    bool fromBridge[NFIELDS];   // a bridge reply gave this field a value
    bool seen[NIDS];
    uint32_t lastMs[NIDS];
    unsigned long frames;

    void ParseInto(Handlers& h, CarState* s, uint32_t id, const uint8_t* data, int len)
    {
        BusMessage m{};
        m.id = id;
        m.dataLength = static_cast<uint8_t>(len > 8 ? 8 : len);
        std::memcpy(m.data, data, m.dataLength);
        processHandlersTuple(h, s, m);
    }

    void Pattern(CarState& s)
    {
        for (const auto& field : CarStateFields::FIELDS)
        {
            if (field.set)
            {
                field.set(s, 0x5A5A5A5A5A5A5A5AULL);
            }
        }
    }

    // The fields one test frame changes, in a zero state or a patterned one.
    void FindWriters(int index, const uint8_t* data)
    {
        CarState* zero = new CarState{};
        CarState* patterned = new CarState{};
        Pattern(*patterned);
        uint64_t before0[NFIELDS], before1[NFIELDS];
        for (size_t f = 0; f < NFIELDS; f++)
        {
            before0[f] = CarStateFields::FIELDS[f].get(*zero);
            before1[f] = CarStateFields::FIELDS[f].get(*patterned);
        }
        Handlers* h = new Handlers();
        ParseInto(*h, zero, IDS[index], data, 8);
        ParseInto(*h, patterned, IDS[index], data, 8);
        for (size_t f = 0; f < NFIELDS; f++)
        {
            if (CarStateFields::FIELDS[f].get(*zero) != before0[f] ||
                CarStateFields::FIELDS[f].get(*patterned) != before1[f])
            {
                writers[f] |= 1u << index;
            }
        }
        delete h;
        delete zero;
        delete patterned;
    }

    bool Known(size_t f, uint32_t now)
    {
        bool any = false, live = false;
        for (int i = 0; i < NIDS; i++)
        {
            if ((writers[f] >> i & 1) && seen[i])
            {
                any = true;
                if (!IsPeriodic(IDS[i]) || now - lastMs[i] < PERIODIC_STALE_MS)
                {
                    live = true;
                }
            }
        }
        return (any && live) || (!any && fromBridge[f]);
    }

    void AppendValue(std::string& out, uint64_t value)
    {
        char buf[32];
        if (value <= 9007199254740992ULL)  // 2^53, as the bridge's cJSON_AddUInt64Smart
        {
            std::snprintf(buf, sizeof buf, "%llu", static_cast<unsigned long long>(value));
        }
        else
        {
            std::snprintf(buf, sizeof buf, "\"%llu\"", static_cast<unsigned long long>(value));
        }
        out += buf;
    }
}

extern "C" void carstate_init(void)
{
    std::lock_guard<std::mutex> guard(lock);
    state = new CarState{};
    handlers = new Handlers();
    // Test frames: the extremes and patterns, every 0x120 block, the doors pop-up of 0x1A1.
    const uint8_t fills[] = {0x00, 0xFF, 0x55, 0xAA, 0x0F, 0xF0, 0x33, 0xCC};
    for (int i = 0; i < NIDS; i++)
    {
        for (uint8_t fill : fills)
        {
            uint8_t data[8];
            std::memset(data, fill, sizeof data);
            FindWriters(i, data);
            if (IDS[i] == 0x120)
            {
                for (uint8_t block = 1; block <= 3; block++)
                {
                    data[0] = static_cast<uint8_t>((fill & 0x3F) | block << 6);
                    FindWriters(i, data);
                }
            }
            if (IDS[i] == 0x1A1)
            {
                data[0] = CAN_POPUP_MSG_SHOW_CATEGORY1;
                data[1] = CAN_POPUP_MSG_DOORS_BOOT_BONNET_REAR_SCREEN_AND_FUEL_TANK_OPEN_2;
                FindWriters(i, data);
            }
        }
    }
}

extern "C" void carstate_feed(uint32_t id, const uint8_t* data, int len, uint32_t now_ms)
{
    const int index = IdIndex(id);
    if (index < 0 || !state)
    {
        return;
    }
    std::lock_guard<std::mutex> guard(lock);
    ParseInto(*handlers, state, id, data, len);
    seen[index] = true;
    lastMs[index] = now_ms;
    frames++;
}

// A flat JSON object's next "name": value pair (numbers, or strings of digits).
static bool NextPair(const char*& p, const char* end, std::string& name, uint64_t& value, bool& isNumber)
{
    while (p < end && *p != '"' && *p != '}')
    {
        p++;
    }
    if (p >= end || *p == '}')
    {
        return false;
    }
    const char* q = static_cast<const char*>(std::memchr(p + 1, '"', static_cast<size_t>(end - p - 1)));
    if (!q)
    {
        return false;
    }
    name.assign(p + 1, q);
    p = q + 1;
    while (p < end && (*p == ' ' || *p == ':'))
    {
        p++;
    }
    const bool quoted = p < end && *p == '"';
    if (quoted)
    {
        p++;
    }
    isNumber = p < end && ((*p >= '0' && *p <= '9') || *p == '-');
    value = 0;
    if (isNumber && *p == '-')
    {
        isNumber = false;  // car state values are unsigned
    }
    while (p < end && *p >= '0' && *p <= '9')
    {
        value = value * 10 + static_cast<uint64_t>(*p - '0');
        p++;
    }
    if (p < end && (*p == '.' || *p == 'e' || *p == 'E'))
    {
        isNumber = false;
    }
    // skip to the end of this value
    if (quoted)
    {
        while (p < end && *p != '"')
        {
            p++;
        }
        if (p < end)
        {
            p++;
        }
    }
    else
    {
        while (p < end && *p != ',' && *p != '}')
        {
            p++;
        }
    }
    return true;
}

// After "key" and its colon (whitespace allowed): the value's first character, or nullptr.
static const char* ValueOf(const char* json, const char* end, const char* key)
{
    const char* p = std::strstr(json, key);
    if (!p || p >= end)
    {
        return nullptr;
    }
    p += std::strlen(key);
    while (p < end && (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n' || *p == ':'))
    {
        p++;
    }
    return p < end ? p : nullptr;
}

extern "C" void carstate_seed(const char* reply, size_t len)
{
    if (!state || !reply)
    {
        return;
    }
    const char* end = reply + len;
    const char* ok = ValueOf(reply, end, "\"ok\"");
    const char* data = ValueOf(reply, end, "\"data\"");
    if (!ok || std::strncmp(ok, "true", 4) != 0 || !data || *data != '{')
    {
        return;
    }
    const char* p = data + 1;
    std::lock_guard<std::mutex> guard(lock);
    std::string name;
    uint64_t value;
    bool isNumber;
    while (NextPair(p, end, name, value, isNumber))
    {
        if (!isNumber)
        {
            continue;
        }
        for (size_t f = 0; f < NFIELDS; f++)
        {
            const auto& field = CarStateFields::FIELDS[f];
            if (field.set && name == field.name)
            {
                // CAN wins: only fields no received frame has written
                bool fromCan = false;
                for (int i = 0; i < NIDS; i++)
                {
                    fromCan = fromCan || ((writers[f] >> i & 1) && seen[i]);
                }
                if (!fromCan)
                {
                    field.set(*state, value);
                    fromBridge[f] = true;
                }
                break;
            }
        }
    }
}

extern "C" char* carstate_reply(uint32_t now_ms)
{
    std::string out = "{\"ok\":true,\"data\":{";
    int count = 0;
    {
        std::lock_guard<std::mutex> guard(lock);
        for (size_t f = 0; state && f < NFIELDS; f++)
        {
            if (!Known(f, now_ms))
            {
                continue;
            }
            if (count++)
            {
                out += ',';
            }
            out += '"';
            out += CarStateFields::FIELDS[f].name;
            out += "\":";
            AppendValue(out, CarStateFields::FIELDS[f].get(*state));
        }
    }
    out += "}}";
    if (count == 0)
    {
        out = "{\"ok\":false,\"error\":\"bridge-offline\"}";
    }
    char* copy = static_cast<char*>(std::malloc(out.size() + 1));
    if (copy)
    {
        std::memcpy(copy, out.c_str(), out.size() + 1);
    }
    return copy;
}

extern "C" int carstate_known(uint32_t now_ms)
{
    std::lock_guard<std::mutex> guard(lock);
    int count = 0;
    for (size_t f = 0; state && f < NFIELDS; f++)
    {
        count += Known(f, now_ms) ? 1 : 0;
    }
    return count;
}

extern "C" unsigned long carstate_frames(void)
{
    std::lock_guard<std::mutex> guard(lock);
    return frames;
}
