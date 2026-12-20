# Use OUT=... to keep the shared library and objects outside the source tree.
CXX ?= g++
CXXFLAGS ?= -O3
OUT ?= libeight.so
WORK := $(abspath $(OUT)).build
COMMON := -std=c++20 -fPIC -Wall -Wextra -Werror -fno-math-errno -fno-trapping-math
ifneq (,$(findstring x86_64,$(shell $(CXX) -dumpmachine)))
VFLAGS := -mavx512f -mavx512ifma
COMMON += -DEIGHT_IFMA
endif
UNITS := prime ifma moments integrate twists
OBJS := $(foreach obj,$(UNITS),$(WORK)/$(obj).o)

.PHONY: all
all: $(OUT)

$(WORK):
	mkdir -p $@

$(WORK)/ifma.o: PRIVATE_FLAGS := $(VFLAGS)

$(WORK)/prime.o: packed.hpp residual.hpp

$(WORK)/%.o: %.cpp native.hpp hasse.hpp order_three.hpp order_four.hpp sieve.hpp Makefile | $(WORK)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(COMMON) $(PRIVATE_FLAGS) -c -o $@ $<

$(OUT): $(OBJS)
	$(CXX) -shared $(LDFLAGS) -Wl,-z,defs -o $@ $^ -lflint -lmpfr -lgmp
