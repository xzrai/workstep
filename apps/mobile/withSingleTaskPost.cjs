const {withMainApplication} = require('expo/config-plugins');

module.exports = config => withMainApplication(config, config => {
  const marker = '    super.onCreate()';
  const original = config.modResults.contents;
  if (original.includes('installTaskPostPolicy()')) return config;
  if (!original.includes(marker)) throw Error('MainApplication.onCreate not found');
  config.modResults.contents = original.replace(marker, marker + '\n    installTaskPostPolicy()');
  const end = config.modResults.contents.lastIndexOf('}');
  config.modResults.contents = config.modResults.contents.slice(0, end) + `
  private fun installTaskPostPolicy() {
    com.facebook.react.modules.network.OkHttpClientProvider.setOkHttpClientFactory {
      com.facebook.react.modules.network.OkHttpClientProvider.createClientBuilder(this)
        .addInterceptor { chain ->
          val request = chain.request()
          val body = request.body
          if (request.method != "POST" || !request.url.encodedPath.endsWith("/api/task/create") || body == null) {
            chain.proceed(request)
          } else {
            val oneShot = object : okhttp3.RequestBody() {
              override fun contentType() = body.contentType()
              override fun contentLength() = body.contentLength()
              override fun writeTo(sink: okio.BufferedSink) = body.writeTo(sink)
              override fun isOneShot() = true
            }
            chain.proceed(request.newBuilder().method("POST", oneShot).build())
          }
        }.build()
    }
  }
}
`;
  return config;
});
