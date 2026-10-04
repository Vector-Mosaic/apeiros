// Test-only, single-threaded compact-page packing kernel. No database, hashing,
// JSON parsing, scientific semantics or persistent state lives in this library.
// Python supplies validated typed keys and canonically encoded value widths.
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace {
using U = std::uint64_t;
constexpr U magic = 0x31504b4e;
constexpr U max_bytes = 64 * 1024 * 1024;
constexpr U max_rows = 100000;
struct BadInput {};
struct Capacity {};

U add(U a, U b) {
    if (b > std::numeric_limits<U>::max() - a) throw BadInput{};
    return a + b;
}

struct Reader {
    const unsigned char* data;
    std::size_t size, cursor = 0;
    U integer() {
        if (size - cursor < 8) throw BadInput{};
        U result = 0;
        for (unsigned int i = 0; i < 8; ++i) result |= U(data[cursor++]) << (8 * i);
        return result;
    }
    std::string bytes(U count) {
        if (count > size - cursor) throw BadInput{};
        std::string result(reinterpret_cast<const char*>(data + cursor), std::size_t(count));
        cursor += std::size_t(count);
        return result;
    }
};

struct Component {
    U tag, json_size;
    std::string raw;
};
using Key = std::vector<U>;

bool equal_component(U a, U b, const std::vector<Component>& components) {
    return a == b || (components[a].tag == components[b].tag && components[a].raw == components[b].raw);
}
Key common(const Key& a, const Key& b, const std::vector<Component>& components) {
    std::size_t width = 0;
    while (width < a.size() && width < b.size() && equal_component(a[width], b[width], components)) ++width;
    return Key(a.begin(), a.begin() + width);
}
U json_width(U tag, const std::string& raw) {
    if (tag == 1) {
        if (raw.empty() || (raw.size() > 1 && raw[0] == '0')) throw BadInput{};
        for (unsigned char c : raw) if (c < '0' || c > '9') throw BadInput{};
        return raw.size(); // Arbitrary-size nonnegative integers remain decimal text.
    }
    if (tag != 0) throw BadInput{};
    U size = 2;
    // Input strings are strict Python UTF-8. JSON ensure_ascii=False retains all
    // non-ASCII bytes; only these ASCII bytes need escaping. Embedded NUL counts.
    for (unsigned char c : raw) {
        const U width = c == '"' || c == '\\' || c == '\b' || c == '\t' ||
            c == '\n' || c == '\f' || c == '\r' ? 2 : (c < 32 ? 6 : 1);
        size = add(size, width);
    }
    return size;
}

struct Profile {
    Key prefix;
    std::vector<U> prefix_sizes, costs;
};
Profile profile(const std::vector<Key>& keys, U static_size, const std::vector<Component>& components) {
    Profile result;
    result.prefix = keys[0];
    result.prefix_sizes.push_back(2);
    U total = 0;
    for (U id : keys[0]) {
        total = add(total, components[id].json_size);
        result.prefix_sizes.push_back(add(add(2, total), result.prefix_sizes.size() - 1));
    }
    std::size_t minimum = keys[0].size();
    for (const auto& key : keys) {
        minimum = std::min(minimum, key.size());
        result.prefix = common(result.prefix, key, components);
    }
    result.costs.assign(minimum + 1, static_size);
    for (const auto& key : keys) {
        total = 0;
        for (U id : key) total = add(total, components[id].json_size);
        for (std::size_t width = 0; width <= minimum; ++width) {
            U suffix = add(2, total);
            if (key.size() > width) suffix = add(suffix, key.size() - width - 1);
            result.costs[width] = add(result.costs[width], suffix);
            if (width < minimum) total -= components[key[width]].json_size;
        }
    }
    return result;
}

struct State {
    U count = 0, size = 0;
    Key prefix;
    std::vector<U> prefix_sizes, costs;
};
State append(const State& old, const Profile& next, U base, const std::vector<Component>& components) {
    State result;
    result.count = add(old.count, 1);
    if (old.count == 0) {
        result.prefix = next.prefix;
        result.prefix_sizes = next.prefix_sizes;
        result.costs = next.costs;
    } else {
        result.prefix = common(old.prefix, next.prefix, components);
        result.prefix_sizes = old.prefix_sizes;
        result.costs.resize(std::min(old.costs.size(), next.costs.size()));
        for (std::size_t i = 0; i < result.costs.size(); ++i) result.costs[i] = add(old.costs[i], next.costs[i]);
    }
    const std::size_t width = result.prefix.size();
    if (width >= result.prefix_sizes.size() || width >= result.costs.size()) throw BadInput{};
    result.size = add(add(add(base, result.prefix_sizes[width] - 2), result.costs[width]), result.count - 1);
    return result;
}

struct Group { U start, count, prefix_width, size; };
void put(unsigned char* output, std::size_t& cursor, U value) {
    for (unsigned int i = 0; i < 8; ++i) output[cursor++] = static_cast<unsigned char>(value >> (8 * i));
}

std::vector<Group> pack(Reader& input) {
    if (input.integer() != magic) throw BadInput{};
    const U leaf = input.integer(), capacity = input.integer();
    const U component_count = input.integer(), row_count = input.integer();
    if (leaf > 1 || capacity == 0 || capacity > max_bytes || row_count > max_rows ||
        component_count > max_bytes / 16) throw BadInput{};
    if (component_count > (input.size - input.cursor) / 16) throw BadInput{};
    std::vector<Component> components;
    components.reserve(std::size_t(component_count));
    for (U i = 0; i < component_count; ++i) {
        const U tag = input.integer(), size = input.integer();
        auto raw = input.bytes(size);
        const U width = json_width(tag, raw);
        components.push_back({tag, width, std::move(raw)});
    }
    std::vector<Profile> profiles;
    profiles.reserve(std::size_t(row_count));
    for (U row = 0; row < row_count; ++row) {
        const U static_size = input.integer(), key_count = input.integer();
        if (key_count != (leaf ? 1U : 2U)) throw BadInput{};
        std::vector<Key> keys;
        for (U k = 0; k < key_count; ++k) {
            const U count = input.integer();
            if (count > (input.size - input.cursor) / 8) throw BadInput{};
            Key key;
            key.reserve(std::size_t(count));
            for (U c = 0; c < count; ++c) {
                const U id = input.integer();
                if (id >= components.size()) throw BadInput{};
                key.push_back(id);
            }
            keys.push_back(std::move(key));
        }
        profiles.push_back(profile(keys, static_size, components));
    }
    if (input.cursor != input.size) throw BadInput{};
    const U base = leaf ? sizeof("{\"key_prefix\":[],\"entries\":[]}") - 1 :
                          sizeof("{\"key_prefix\":[],\"children\":[]}") - 1;
    std::vector<Group> groups;
    State current;
    U start = 0;
    for (U row = 0; row < row_count; ++row) {
        const State alone = append(State{}, profiles[row], base, components);
        if (alone.size > capacity) throw Capacity{}; // Same even if grouped prefix could fit.
        State proposed = append(current, profiles[row], base, components);
        if (current.count && proposed.size > capacity) {
            groups.push_back({start, current.count, current.prefix.size(), current.size});
            start = row;
            current = alone;
        } else current = std::move(proposed);
    }
    if (current.count) groups.push_back({start, current.count, current.prefix.size(), current.size});
    if (groups.size() >= 2) {
        const U first = groups[groups.size() - 2].start;
        const std::size_t count = std::size_t(row_count - first);
        std::vector<State> suffix(count + 1);
        for (std::size_t i = count; i-- > 0;) suffix[i] = append(suffix[i + 1], profiles[first + i], base, components);
        State prefix, best_left, best_right;
        bool found = false;
        U best_difference = 0, best_split = 0;
        for (std::size_t split = 1; split < count; ++split) {
            prefix = append(prefix, profiles[first + split - 1], base, components);
            const State& right = suffix[split];
            if (prefix.size > capacity || right.size > capacity) continue;
            const U difference = prefix.size > right.size ? prefix.size - right.size : right.size - prefix.size;
            // Ascending split order gives the unchanged smallest-ordinal tie break.
            if (!found || difference < best_difference) {
                found = true;
                best_difference = difference;
                best_split = split;
                best_left = prefix;
                best_right = right;
            }
        }
        if (found) {
            groups[groups.size() - 2] = {first, best_split, best_left.prefix.size(), best_left.size};
            groups.back() = {first + best_split, U(count) - best_split, best_right.prefix.size(), best_right.size};
        }
    }
    return groups;
}
} // namespace

extern "C" int rh_pack(const unsigned char* input, std::size_t input_size,
                       unsigned char* output, std::size_t output_capacity, std::size_t* written) noexcept {
    if (!written) return 1;
    *written = 0;
    if (!input || !output || input_size > max_bytes) return 1;
    try {
        Reader reader{input, input_size};
        const auto groups = pack(reader);
        if (groups.size() > (std::numeric_limits<std::size_t>::max() - 8) / 32) return 1;
        const std::size_t required = 8 + 32 * groups.size();
        if (required > output_capacity) return 3;
        std::size_t cursor = 0;
        put(output, cursor, groups.size());
        for (const auto& group : groups) {
            put(output, cursor, group.start); put(output, cursor, group.count);
            put(output, cursor, group.prefix_width); put(output, cursor, group.size);
        }
        *written = cursor;
        return 0;
    } catch (const Capacity&) { return 2; }
      catch (...) { return 1; }
}
