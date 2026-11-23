// The C++ side of the table cross-check (can_table/crosscheck.py): built on the
// build machine with the bridge's code (can_table/bridge/src), it prints JSON:
//
//   members  where each struct member the table names sits in its carstate.json
//            field (set the member to all ones, read the field)
//   defaults every carstate.json field of a new CarState (some aren't 0)
//   cases    random frames of the table's IDs, fed in order to the bridge's
//            Parse() into one CarState, with every carstate.json field that
//            differs from its default after each frame (decimal strings)
//
// The JavaScript decoder (decoder.js) is fed the same frames and must give the
// same fields.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <tuple>

#include "Helpers/CarState.hpp"
#include "Helpers/CarStateFields.hpp"
#include "Helpers/MessageHandlerTupleTemplates.hpp"
// crosscheck_gen.h, written by crosscheck.py from the table: the handlers' includes,
// CROSSCHECK_HANDLERS, CROSSCHECK_IDS and CROSSCHECK_MEMBERS (MEMBER(field, member) ...)
#include "crosscheck_gen.h"

namespace
{
    using Handlers = std::tuple<CROSSCHECK_HANDLERS>;
    constexpr uint32_t IDS[] = {CROSSCHECK_IDS};
    constexpr uint32_t NIDS = sizeof(IDS) / sizeof(IDS[0]);

    uint64_t rng = 0x9E3779B97F4A7C15ULL;
    uint32_t Next()
    {
        rng ^= rng << 13;
        rng ^= rng >> 7;
        rng ^= rng << 17;
        return static_cast<uint32_t>(rng >> 16);
    }

    uint64_t FieldValue(const CarState& s, const char* name)
    {
        for (const auto& field : CarStateFields::FIELDS)
        {
            if (std::strcmp(field.name, name) == 0)
            {
                return field.get(s);
            }
        }
        std::fprintf(stderr, "no carstate.json field %s\n", name);
        return 0;
    }

    bool first = true;
    void Member(const char* field, const char* member, void (*set)(CarState&))
    {
        CarState* s = new CarState{};
        set(*s);
        const uint64_t mask = FieldValue(*s, field);
        delete s;
        int bit = mask ? __builtin_ctzll(mask) : -1;
        int width = __builtin_popcountll(mask);
        bool contiguous = mask && ((mask >> bit) & ((mask >> bit) + 1)) == 0;
        std::printf("%s\n    \"%s.%s\": { \"field\": \"%s\", \"bit\": %d, \"width\": %d%s }", first ? "" : ",", field,
                    member, field, bit, width, contiguous ? "" : ", \"contiguous\": false");
        first = false;
    }
}

#define MEMBER(field, member) Member(#field, #member, [](CarState& s) { s.field.data.member = ~0u; })

int main(int argc, char** argv)
{
    const int count = argc > 1 ? std::atoi(argv[1]) : 20000;
    std::printf("{\n  \"members\": {");
    CROSSCHECK_MEMBERS
    std::printf("\n  },\n  \"defaults\": {");
    CarState* state = new CarState{};
    constexpr size_t NFIELDS = sizeof(CarStateFields::FIELDS) / sizeof(CarStateFields::FIELDS[0]);
    uint64_t defaults[NFIELDS];
    for (size_t f = 0; f < NFIELDS; f++)
    {
        defaults[f] = CarStateFields::FIELDS[f].get(*state);
        std::printf("%s\"%s\": \"%llu\"", f ? ", " : "", CarStateFields::FIELDS[f].name,
                    static_cast<unsigned long long>(defaults[f]));
    }
    std::printf("},\n  \"cases\": [");

    Handlers* handlers = new Handlers();
    for (int n = 0; n < count; n++)
    {
        BusMessage m{};
        m.id = IDS[Next() % NIDS];
        m.dataLength = static_cast<uint8_t>(Next() % 10 == 0 ? Next() % 9 : 8);
        for (int i = 0; i < 8; i++)
        {
            // some all-zero and all-one bytes, so map defaults and limits come up
            const uint32_t r = Next() % 8;
            m.data[i] = static_cast<uint8_t>(r == 0 ? 0x00 : r == 1 ? 0xFF : Next());
        }
        if (m.id == 0x1A1 && Next() % 5 < 2)
        {
            m.data[0] = 0x80;  // the doors pop-up
            m.data[1] = 0xDE;
        }
        for (int i = m.dataLength; i < 8; i++)
        {
            m.data[i] = 0;
        }
        processHandlersTuple(*handlers, state, m);

        std::printf("%s\n    [\"%03X\", \"", n ? "," : "", m.id);
        for (int i = 0; i < m.dataLength; i++)
        {
            std::printf("%02X", m.data[i]);
        }
        std::printf("\", {");
        bool any = false;
        for (size_t f = 0; f < NFIELDS; f++)
        {
            const auto& field = CarStateFields::FIELDS[f];
            const uint64_t v = field.get(*state);
            if (v != defaults[f])
            {
                std::printf("%s\"%s\": \"%llu\"", any ? ", " : "", field.name, static_cast<unsigned long long>(v));
                any = true;
            }
        }
        std::printf("}]");
    }
    std::printf("\n  ]\n}\n");
    delete handlers;
    delete state;
    return 0;
}
