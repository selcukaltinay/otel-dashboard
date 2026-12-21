CC ?= gcc
CFLAGS ?= -O2 -g -Wall -Wextra -fPIC
LDLIBS = -lpthread

all: libmwtest.so mwt_pub mwt_sub

libmwtest.so: mwtest.c mwtest.h
	$(CC) $(CFLAGS) -shared -o $@ mwtest.c $(LDLIBS)

mwt_pub: apps.c libmwtest.so
	$(CC) $(CFLAGS) -DMWT_PUB -o $@ apps.c -L. -lmwtest -Wl,-rpath,'$$ORIGIN' $(LDLIBS)

mwt_sub: apps.c libmwtest.so
	$(CC) $(CFLAGS) -DMWT_SUB -o $@ apps.c -L. -lmwtest -Wl,-rpath,'$$ORIGIN' $(LDLIBS)

clean:
	rm -f libmwtest.so mwt_pub mwt_sub

.PHONY: all clean
