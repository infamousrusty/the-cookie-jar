package io.github.infamousrusty.cookiejar.phone

/**
 * Writes the little JSON that is sent. The same values always give the same bytes, because the
 * key of an upload is made of them.
 */
internal object Json {
    fun write(value: Any): String = buildString { put(value) }

    private fun StringBuilder.put(value: Any) {
        when (value) {
            is String -> quote(value)
            is Int, is Long -> append(value.toString())
            is Double -> append(value.toBigDecimal().stripTrailingZeros().toPlainString())
            is Map<*, *> -> between('{', '}', value.entries) { (name, held) ->
                quote(name as String)
                append(':')
                put(requireNotNull(held))
            }
            is List<*> -> between('[', ']', value) { put(requireNotNull(it)) }
            else -> error("not written: ${value::class}")
        }
    }

    private fun <T> StringBuilder.between(open: Char, close: Char, all: Iterable<T>, each: (T) -> Unit) {
        append(open)
        all.forEachIndexed { at, one ->
            if (at > 0) append(',')
            each(one)
        }
        append(close)
    }

    private fun StringBuilder.quote(text: String) {
        append('"')
        for (letter in text) {
            when {
                letter == '"' || letter == '\\' -> append('\\').append(letter)
                letter < ' ' -> append("\\u%04x".format(letter.code))
                else -> append(letter)
            }
        }
        append('"')
    }
}
